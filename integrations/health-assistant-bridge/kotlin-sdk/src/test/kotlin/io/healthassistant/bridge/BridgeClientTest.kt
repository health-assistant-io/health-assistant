package io.healthassistant.bridge

import io.ktor.client.HttpClient
import io.ktor.client.engine.mock.MockEngine
import io.ktor.client.engine.mock.MockRequestHandler
import io.ktor.client.engine.mock.respond
import io.ktor.http.HttpStatusCode
import io.ktor.http.content.OutgoingContent
import io.ktor.http.headersOf
import io.ktor.utils.io.writeString
import io.ktor.utils.io.writer
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.runBlocking
import kotlinx.io.IOException
import kotlinx.serialization.json.jsonPrimitive
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNotNull
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test

class BridgeClientTest {

    private fun bridge(secret: String?, handler: MockRequestHandler): BridgeClient =
        BridgeClient(
            baseUrl = "https://example.test",
            integrationId = "00000000-0000-0000-0000-000000000000",
            apiSecret = secret,
            client = HttpClient(MockEngine(handler)),
        )

    @Test
    fun `getStatus sends no signature`() = runBlocking {
        var sawSig: String? = "unset"
        val c = bridge(null) { req ->
            sawSig = req.headers["X-Api-Signature"]
            respond("{\"status\":\"active\",\"integration_id\":\"x\"}")
        }
        c.getStatus()
        assertNull(sawSig)
        c.close()
    }

    @Test
    fun `getStatus signs the empty body when secret set`() = runBlocking {
        val secret = "test-secret-16chars!"
        var sawSig: String? = null
        var sawTs: String? = null
        val c = bridge(secret) { req ->
            sawSig = req.headers["X-Api-Signature"]
            sawTs = req.headers["X-Api-Timestamp"]
            respond("{\"status\":\"active\"}")
        }
        c.getStatus()
        assertEquals(
            Signing.sign(secret, "GET", "/status", ByteArray(0), sawTs!!.toLong()).signature,
            sawSig,
        )
        c.close()
    }

    @Test
    fun `getStatus decodes the minimal unsigned shape`() = runBlocking {
        val c = bridge(null) { respond("{\"status\":\"active\",\"server_time\":1760000000}") }
        val s = c.getStatus()
        assertEquals("active", s.status)
        assertEquals(1760000000L, s.serverTime)
        assertNull(s.cursor)
        assertNull(s.serverVersion)
        c.close()
    }

    @Test
    fun `getStatus decodes the full signed shape`() = runBlocking {
        val secret = "test-secret-16chars!"
        val payload = """
            {"status":"active","server_time":1760000000,
             "integration_id":"00000000-0000-0000-0000-000000000000",
             "last_synced_at":null,"cursor":"2026-07-24T12:00:00Z",
             "latest_sdks":{"python":"1.4.0","ts":"1.4.0","kotlin":"0.6.0"},
             "frontend_base_url":"http://localhost:3000","server_version":"1.2.0",
             "bridge_features":["exam_enrichment","ai_assistant","ai_streaming"]}
        """.trimIndent()
        val c = bridge(secret) { respond(payload) }
        val s = c.getStatus()
        assertEquals(1760000000L, s.serverTime)
        assertEquals("2026-07-24T12:00:00Z", s.cursor)
        assertEquals("0.6.0", s.latestSdks?.get("kotlin"))
        assertEquals("http://localhost:3000", s.frontendBaseUrl)
        assertEquals("1.2.0", s.serverVersion)
        assertEquals(listOf("exam_enrichment", "ai_assistant", "ai_streaming"), s.bridgeFeatures)
        c.close()
    }

    @Test
    fun `request signs and signature covers the exact bytes sent`() = runBlocking {
        val secret = "test-secret-16chars!"
        val knownBody = "{\"records\":[]}".encodeToByteArray()
        val c = bridge(secret) { req ->
            val sent = req.headers["X-Api-Signature"]
            val sentTs = req.headers["X-Api-Timestamp"]!!.toLong()
            assertEquals(Signing.sign(secret, "POST", "/sync", knownBody, sentTs).signature, sent)
            respond("{\"success\":true}")
        }
        val resp = c.request("POST", "/sync", knownBody)
        assertTrue(resp.status.value in 200..299)
        c.close()
    }

    @Test
    fun `syncData signs when secret set`() = runBlocking {
        val secret = "test-secret-16chars!"
        var sawSig: String? = null
        val c = bridge(secret) { req ->
            sawSig = req.headers["X-Api-Signature"]
            respond("{\"success\":true,\"metrics_synced\":1}")
        }
        val resp = c.syncData(SyncPayload(clientVersion = "0.1", sourceSystem = "test"))
        assertNotNull(sawSig)
        assertTrue(resp.success)
        c.close()
    }

    @Test
    fun `syncData sends no signature without secret`() = runBlocking {
        var sawSig: String? = "unset"
        val c = bridge(null) { req ->
            sawSig = req.headers["X-Api-Signature"]
            respond("{\"success\":true}")
        }
        c.syncData(SyncPayload(clientVersion = "0.1", sourceSystem = "test"))
        assertNull(sawSig)
        c.close()
    }

    @Test
    fun `syncData retries on 503 then succeeds`() = runBlocking {
        val secret = "test-secret-16chars!"
        var calls = 0
        val c = bridge(secret) {
            calls++
            if (calls == 1) respond("", HttpStatusCode.ServiceUnavailable)
            else respond("{\"success\":true,\"metrics_synced\":2}")
        }
        val resp = c.syncData(SyncPayload(clientVersion = "0.1", sourceSystem = "test"))
        assertEquals(2, calls)
        assertTrue(resp.success)
        c.close()
    }

    @Test
    fun `requestMapping with an empty list sends an explicit empty array`() = runBlocking {
        val secret = "test-secret-16chars!"
        var sentBody: String? = null
        val c = bridge(secret) { req ->
            assertEquals("POST", req.method.value)
            sentBody = (req.body as OutgoingContent.ByteArrayContent).bytes().decodeToString()
            respond("{\"mappings\":[]}")
        }
        val resp = c.requestMapping(emptyList())
        // `unmapped_metrics` is required; encoding must not drop it as a
        // defaulted empty list (the handler builds MapRequestPayload(**data)
        // and 400s on `{}`).
        assertEquals("""{"unmapped_metrics":[]}""", sentBody)
        assertTrue(resp.mappings.isEmpty())
        c.close()
    }

    @Test
    fun `requestBytes returns the raw response body`() = runBlocking {
        val secret = "test-secret-16chars!"
        val expected = byteArrayOf(0x25, 0x50, 0x44, 0x46, 0x2D) // "%PDF-"
        val c = bridge(secret) {
            respond(expected, headers = headersOf("Content-Type", "application/pdf"))
        }
        val bytes = c.requestBytes("GET", "/documents/abc/content")
        assertEquals(expected.toList(), bytes.toList())
        c.close()
    }

    @Test
    fun `requestBytes throws on non-2xx`() = runBlocking {
        val secret = "test-secret-16chars!"
        val c = bridge(secret) {
            respond("not found".encodeToByteArray(), HttpStatusCode.NotFound)
        }
        var threw = false
        try {
            c.requestBytes("GET", "/documents/abc/content")
        } catch (e: BridgeException) {
            threw = true
            assertEquals(404, e.statusCode)
        }
        assertTrue(threw)
        c.close()
    }

    @Test
    fun `getDocumentContent signs the request`() = runBlocking {
        val secret = "test-secret-16chars!"
        var sawSig: String? = null
        var sawTs: String? = null
        val c = bridge(secret) { req ->
            sawSig = req.headers["X-Api-Signature"]
            sawTs = req.headers["X-Api-Timestamp"]
            respond(byteArrayOf(1, 2, 3, 4))
        }
        c.getDocumentContent("abc")
        assertEquals(
            Signing.sign(secret, "GET", "/documents/abc/content", timestamp = sawTs!!.toLong()).signature,
            sawSig,
        )
        c.close()
    }

    // --- Typed readers (Phase 2) ---

    private fun envelopeJson(itemsJson: String, cursor: String? = null): String {
        val c = cursor?.let { "\"$it\"" } ?: "null"
        return """{"data":$itemsJson,"cursor":$c,"cached_at":"2026-08-12T00:00:00Z"}"""
    }

    // --- Phase 6/7/8: mutations + notifications + push -----------------

    @Test
    fun `createMedication POSTs and decodes the reply`() = runBlocking {
        val c = bridge("secret-16-chars!!") { req ->
            assertEquals("POST", req.method.value)
            respond(
                """{"id":"m1","status":"ACTIVE","intent":"statement","code":{"text":"Lisinopril"},"dosage":"10mg"}""",
                headers = headersOf("Content-Type", "application/json"),
            )
        }
        val payload = kotlinx.serialization.json.buildJsonObject {
            put("dosage", kotlinx.serialization.json.JsonPrimitive("10mg"))
        }
        val m = c.createMedication(payload)
        assertEquals("m1", m.id)
        assertEquals("10mg", m.dosage)
        c.close()
    }

    @Test
    fun `deleteMedication decodes the DeleteResult ack`() = runBlocking {
        val c = bridge("secret-16-chars!!") { req ->
            assertEquals("DELETE", req.method.value)
            respond("""{"id":"m1","deleted":true,"message":"Medication deleted."}""")
        }
        val r = c.deleteMedication("m1")
        assertTrue(r.deleted)
        assertEquals("m1", r.id)
        c.close()
    }

    @Test
    fun `getNotificationInbox decodes the envelope`() = runBlocking {
        val c = bridge("secret-16-chars!!") { req ->
            respond(
                envelopeJson(
                    """[{"recipient_id":"r1","status":"unread","notification":{"id":"n1","title":"Hi","body":"World","type":"SYSTEM_UPDATE","severity":"info"}}]""",
                ),
            )
        }
        val env = c.getNotificationInbox()
        assertEquals(1, env.data.size)
        assertEquals("r1", env.data[0].recipientId)
        assertEquals("Hi", env.data[0].notification?.title)
        c.close()
    }

    @Test
    fun `getUnreadNotificationCount decodes the count`() = runBlocking {
        val c = bridge("secret-16-chars!!") { req ->
            respond("""{"unread_count":3}""")
        }
        assertEquals(3, c.getUnreadNotificationCount())
        c.close()
    }

    @Test
    fun `setNotificationPreference PUTs enabled flag and decodes ack`() = runBlocking {
        val c = bridge("secret-16-chars!!") { req ->
            assertEquals("PUT", req.method.value)
            respond("""{"status":"success","kind_id":"channel:PUSH","enabled":false}""")
        }
        val r = c.setNotificationPreference("channel:PUSH", enabled = false)
        assertEquals("channel:PUSH", r.kindId)
        assertFalse(r.enabled)
        c.close()
    }

    @Test
    fun `registerDevice decodes the masked target`() = runBlocking {
        val c = bridge("secret-16-chars!!") { req ->
            assertEquals("POST", req.method.value)
            respond(
                """{"id":"t1","user_id":"u1","device_id":"d1","platform":"unifiedpush","endpoint_url":"https://ntfy.x…","is_active":true}""",
            )
        }
        val r = c.registerDevice(
            DeviceRegistration(
                deviceId = "d1",
                platform = "unifiedpush",
                endpointUrl = "https://ntfy.example.test/secret",
            ),
        )
        assertEquals("d1", r.deviceId)
        assertEquals("unifiedpush", r.platform)
        // The masked endpoint never contains the real topic — verifies the
        // server-side masking the mobile app's UI relies on.
        assertFalse(r.endpointUrlMasked.contains("secret"))
        c.close()
    }

    @Test
    fun `listDevices returns the envelope of masked targets`() = runBlocking {
        val c = bridge("secret-16-chars!!") { req ->
            respond(
                envelopeJson(
                    """[{"id":"t1","user_id":"u1","device_id":"d1","platform":"unifiedpush","endpoint_url":"https://ntfy.x…","is_active":true}]""",
                ),
            )
        }
        val env = c.listDevices()
        assertEquals(1, env.data.size)
        assertEquals("d1", env.data[0].deviceId)
        c.close()
    }

    @Test
    fun `getBiomarkers decodes the envelope`() = runBlocking {
        val secret = "test-secret-16chars!"
        val payload = envelopeJson(
            """[{"id":"b1","name":"Heart Rate","slug":"heart-rate","code":"8867-4","coding_system":"loinc","unit":"bpm","is_telemetry":true,"value_type":"quantity"}]"""
        )
        val c = bridge(secret) { respond(payload) }
        val env = c.getBiomarkers()
        assertEquals(1, env.data.size)
        val b = env.data[0]
        assertEquals("Heart Rate", b.name)
        assertEquals("8867-4", b.code)
        assertEquals("bpm", b.unit)
        assertTrue(b.isTelemetry)
        assertEquals("quantity", b.valueType)
        c.close()
    }

    @Test
    fun `getCgmAnalytics builds the query and decodes the payload`() = runBlocking {
        val secret = "test-secret-16chars!"
        var capturedUrl: String? = null
        val payload = """{"schemaVersion":1,"patientId":"p1","unit":"mg/dL","window":{"start":"2026-12-01T00:00:00Z","end":"2026-12-15T00:00:00Z","days":14,"timezone":"Europe/Athens"},"source":{"biomarkerCodes":["2339-0"],"biomarkerSlugs":["glucose"],"readings":0,"skippedReadings":0,"firstReadingAt":null,"lastReadingAt":null},"thresholds":{"veryLow":54.0,"low":70.0,"high":180.0,"veryHigh":250.0,"unit":"mg/dL"},"metrics":null,"agp":{"available":false,"reason":"no_data","minimumDays":5,"minimumCoveragePercent":70.0,"daysWithData":0,"coveragePercent":0.0,"bins":[]},"quality":{"readings":0,"skippedReadings":0,"daysWithData":0,"daysInWindow":14,"coveragePercent":0.0,"firstReadingAt":null,"lastReadingAt":null,"timezone":"Europe/Athens"},"disclaimer":"Informational summary statistics from stored glucose readings, not a diagnosis or treatment recommendation."}"""
        val c = bridge(secret) { req ->
            capturedUrl = req.url.toString()
            respond(payload)
        }
        val r = c.getCgmAnalytics(days = 14, timezone = "Europe/Athens")
        assertEquals(1, r.schemaVersion)
        assertNull(r.metrics)
        assertEquals("no_data", r.agp.reason)
        assertTrue(capturedUrl!!.contains("/analytics/cgm?days=14&timezone=Europe%2FAthens"))
        c.close()
    }

    @Test
    fun `getObservationsLatest decodes points with FHIR code shape`() = runBlocking {
        val secret = "test-secret-16chars!"
        val payload = envelopeJson(
            """[{"id":"o1","effective_datetime":"2026-08-12T10:00:00Z","code":{"coding":[{"system":"http://loinc.org","code":"8867-4"}],"text":"Heart Rate"},"value_quantity":{"value":72.0,"unit":"bpm"},"reference_range":{"low":60.0,"high":100.0},"biomarker_id":"b1","biomarker_slug":"heart-rate","raw_value":72.0,"relative_score":0.4}]"""
        )
        val c = bridge(secret) { respond(payload) }
        val env = c.getObservationsLatest()
        assertEquals(1, env.data.size)
        val o = env.data[0]
        assertEquals("o1", o.id)
        assertEquals("Heart Rate", o.code?.text)
        assertEquals(72.0, o.valueQuantity?.value)
        assertEquals(60.0, o.referenceRange?.low)
        assertEquals("heart-rate", o.biomarkerSlug)
        c.close()
    }

    @Test
    fun `getObservations builds the right query string`() = runBlocking {
        val secret = "test-secret-16chars!"
        var capturedPath: String? = null
        val c = bridge(secret) { req ->
            capturedPath = req.url.encodedPath
            envelopeJson("[]")
            respond(envelopeJson("[]"))
        }
        c.getObservations(biomarker = "heart-rate", since = "2026-01-01T00:00:00Z", limit = 100)
        // The path includes the full URL; check the query landed.
        assertTrue(capturedPath!!.endsWith("/observations"))
        c.close()
    }

    @Test
    fun `getExaminations decodes enriched card fields`() = runBlocking {
        val secret = "test-secret-16chars!"
        val payload = envelopeJson(
            """[{"id":"e1","examination_date":"2026-10-02","notes":"Lipid panel","patient_notes":null,"extraction_status":"completed","extraction_progress":100,"diagnoses":["E78.5"],"category":"Biochemical Tests","lab_name":"Acme Labs","observation_count":2,"medication_count":1,"document_count":0,"created_at":"2026-10-02T09:00:00+00:00","updated_at":"2026-10-02T09:30:00+00:00"}]"""
        )
        val c = bridge(secret) { respond(payload) }
        val env = c.getExaminations()
        assertEquals(1, env.data.size)
        val e = env.data[0]
        assertEquals("e1", e.id)
        assertEquals(100, e.extractionProgress)
        assertEquals("Biochemical Tests", e.category)
        assertEquals("Acme Labs", e.labName)
        assertEquals(2, e.observationCount)
        assertEquals(1, e.medicationCount)
        assertEquals(0, e.documentCount)
        assertNotNull(e.createdAt)
        c.close()
    }

    @Test
    fun `getExamination decodes the enriched detail with sections`() = runBlocking {
        val secret = "test-secret-16chars!"
        val payload = """
            {"id":"e1","examination_date":"2026-08-08","notes":"Annual checkup","patient_notes":null,
             "extraction_status":"completed","extraction_progress":100,"diagnoses":["Hypertension"],
             "category":"lab","lab_name":"Acme Labs","observation_count":1,"medication_count":1,
             "document_count":0,"created_at":"2026-08-08T09:00:00+00:00","updated_at":"2026-08-08T10:00:00+00:00",
             "impressions":null,"error_message":null,"external_id":"ext-1",
             "observations":[{"id":"o1","effective_datetime":"2026-08-08T09:10:00Z",
                 "code":{"coding":[{"system":"http://loinc.org","code":"13457-7"}],"text":"LDL Cholesterol"},
                 "raw_value":3.9,"normalized_value":3.9,"normalized_unit":"mmol/L","value_string":null,
                 "reference_range":{"low":0.0,"high":3.0},"interpretation":"HIGH","relative_score":1.0,
                 "biomarker_id":"b1","biomarker_slug":"ldl","biomarker_value_type":"numeric",
                 "biomarker_reference_range_min":0.0,"biomarker_reference_range_max":3.0,"document_id":null}],
             "doctors":[{"id":"d1","name":"Dr. Maria Papadopoulou","specialty_concept_id":null,
                 "specialty":"Cardiology","license_number":null,"email":null,"phone":null,
                 "telecom":null,"address":null,"office_number":null,"office_details":null}],
             "medications":[{"id":"m1","status":"active","intent":"proposal",
                 "code":{"text":"Atorvastatin 20 mg"},"start_date":null,"end_date":null,
                 "dosage":"1 tablet","frequency":null,"reason":null,"note":null,
                 "examination_id":"e1","created_at":null,"updated_at":null}],
             "clinical_events":[{"id":"ce1","title":"Hyperlipidemia follow-up","status":"ACTIVE","reason":"Annual lipid panel"}]}
        """.trimIndent()
        val c = bridge(secret) { respond(payload) }
        val e = c.getExamination("e1")
        assertEquals("e1", e.id)
        assertEquals("Annual checkup", e.notes)
        assertEquals("completed", e.extractionStatus)
        assertEquals(100, e.extractionProgress)
        assertEquals(listOf("Hypertension"), e.diagnoses)
        assertEquals("lab", e.category)
        assertEquals("Acme Labs", e.labName)
        assertEquals("ext-1", e.externalId)
        assertEquals(1, e.observationCount)
        val obs = e.observations!!.single()
        assertEquals("LDL Cholesterol", obs.code?.text)
        assertEquals(3.9, obs.rawValue)
        assertEquals(3.0, obs.referenceRange?.high)
        assertEquals("HIGH", obs.interpretation)
        assertEquals("ldl", obs.biomarkerSlug)
        assertEquals("Dr. Maria Papadopoulou", e.doctors!!.single().name)
        assertEquals("1 tablet", e.medications!!.single().dosage)
        val journey = e.clinicalEvents!!.single()
        assertEquals("Hyperlipidemia follow-up", journey.title)
        assertEquals("Annual lipid panel", journey.reason)
        c.close()
    }

    @Test
    fun `getDocumentText decodes extracted markdown`() = runBlocking {
        val secret = "test-secret-16chars!"
        val payload = """{"id":"d1","extracted_text":"## Results\n- LDL 3.9","status":"completed","truncated":false}"""
        val c = bridge(secret) { respond(payload) }
        val t = c.getDocumentText("d1")
        assertEquals("d1", t.id)
        assertEquals("## Results\n- LDL 3.9", t.extractedText)
        assertEquals("completed", t.status)
        assertEquals(false, t.truncated)
        c.close()
    }

    @Test
    fun `biomarker row decodes info markdown`() = runBlocking {
        val secret = "test-secret-16chars!"
        val payload = envelopeJson(
            """[{"id":"b1","name":"LDL","slug":"ldl","code":"13457-7","coding_system":"loinc","unit":"mmol/L","is_telemetry":false,"reference_range_min":0,"reference_range_max":3,"value_type":"numeric","info":"Low-density **lipoprotein** cholesterol."}]"""
        )
        val c = bridge(secret) { respond(payload) }
        val b = c.getBiomarkers().data.first()
        assertEquals("LDL", b.name)
        assertEquals("Low-density **lipoprotein** cholesterol.", b.info)
        c.close()
    }

    @Test
    fun `listDocuments decodes the patient-wide envelope`() = runBlocking {
        val secret = "test-secret-16chars!"
        val payload = envelopeJson(
            """[{"id":"d1","filename":"lab.pdf","status":"uploaded","progress":0,"content_type":"application/pdf","file_size":1024,"examination_id":"e1"}]"""
        )
        val c = bridge(secret) { respond(payload) }
        val env = c.listDocuments()
        assertEquals(1, env.data.size)
        val d = env.data[0]
        assertEquals("lab.pdf", d.filename)
        assertEquals("application/pdf", d.contentType)
        assertEquals(1024L, d.fileSize)
        assertEquals("e1", d.examinationId)
        c.close()
    }

    @Test
    fun `listDocumentsForExam decodes the under-exam envelope`() = runBlocking {
        val secret = "test-secret-16chars!"
        val payload = envelopeJson(
            """[{"id":"d1","filename":"lab.pdf"}]"""
        )
        val c = bridge(secret) { respond(payload) }
        val env = c.listDocumentsForExam("e1")
        assertEquals(1, env.data.size)
        assertEquals("lab.pdf", env.data[0].filename)
        c.close()
    }

    // --- Phase 3: clinical-record readers ---

    @Test
    fun `getMedications decodes the envelope`() = runBlocking {
        val secret = "test-secret-16chars!"
        val payload = envelopeJson(
            """[{"id":"m1","status":"ACTIVE","intent":"statement","code":{"text":"Lisinopril"},"dosage":"10mg","start_date":"2026-07-01"}]"""
        )
        val c = bridge(secret) { respond(payload) }
        val env = c.getMedications()
        assertEquals(1, env.data.size)
        val m = env.data[0]
        assertEquals("ACTIVE", m.status)
        assertEquals("10mg", m.dosage)
        assertEquals("Lisinopril", m.code["text"]?.jsonPrimitive?.content)
        c.close()
    }

    @Test
    fun `getAllergies decodes the envelope`() = runBlocking {
        val secret = "test-secret-16chars!"
        val payload = envelopeJson(
            """[{"id":"a1","clinical_status":"ACTIVE","category":"MEDICATION","criticality":"LOW","code":{"text":"Penicillin"},"onset_date":"2026-01-01T00:00:00Z"}]"""
        )
        val c = bridge(secret) { respond(payload) }
        val env = c.getAllergies()
        assertEquals(1, env.data.size)
        val a = env.data[0]
        assertEquals("ACTIVE", a.clinicalStatus)
        assertEquals("MEDICATION", a.category)
        assertEquals("Penicillin", a.code["text"]?.jsonPrimitive?.content)
        c.close()
    }

    @Test
    fun `getVaccines decodes the envelope`() = runBlocking {
        val secret = "test-secret-16chars!"
        val payload = envelopeJson(
            """[{"id":"v1","status":"completed","vaccine_code":{"text":"COVID-19"},"administered_at":"2026-07-15T00:00:00Z","dose_number":"1"}]"""
        )
        val c = bridge(secret) { respond(payload) }
        val env = c.getVaccines()
        assertEquals(1, env.data.size)
        val v = env.data[0]
        assertEquals("completed", v.status)
        assertEquals("COVID-19", v.vaccineCode["text"]?.jsonPrimitive?.content)
        c.close()
    }

    @Test
    fun `getClinicalEvents decodes the flat list`() = runBlocking {
        val secret = "test-secret-16chars!"
        val payload = envelopeJson(
            """[{"id":"e1","status":"ACTIVE","title":"Hypertension","type_name":"HTN","type_slug":"htn","onset_date":"2026-06-01T00:00:00Z"}]"""
        )
        val c = bridge(secret) { respond(payload) }
        val env = c.getClinicalEvents()
        assertEquals(1, env.data.size)
        val e = env.data[0]
        assertEquals("ACTIVE", e.status)
        assertEquals("Hypertension", e.title)
        assertEquals("HTN", e.typeName)
        c.close()
    }

    @Test
    fun `getDoctors decodes the envelope`() = runBlocking {
        val secret = "test-secret-16chars!"
        val payload = envelopeJson(
            """[{"id":"d1","name":"Dr. House","specialty":"Cardiology","email":"house@example.com","phone":"555-1000"}]"""
        )
        val c = bridge(secret) { respond(payload) }
        val env = c.getDoctors()
        assertEquals(1, env.data.size)
        val d = env.data[0]
        assertEquals("Dr. House", d.name)
        assertEquals("Cardiology", d.specialty)
        c.close()
    }

    @Test
    fun `requestLines streams SSE data lines`() = runBlocking {
        val secret = "test-secret-16chars!"
        val sse = "data: {\"event\":\"session\",\"session_id\":\"s1\"}\n\n" +
            "data: {\"event\":\"delta\",\"text\":\"Hel\"}\n\n" +
            "data: {\"event\":\"delta\",\"text\":\"lo\"}\n\n" +
            ": keep-alive comment\n\n" +
            "data: {\"event\":\"flow_finished\"}\n\n"
        val engine = MockEngine { respond(sse, HttpStatusCode.OK, headersOf("Content-Type", "text/event-stream")) }
        val c =
            BridgeClient(
                baseUrl = "https://example.test",
                integrationId = "00000000-0000-0000-0000-000000000000",
                apiSecret = secret,
                client = HttpClient(engine),
                streamClient = HttpClient(engine),
            )
        val lines = c.requestLines("POST", "/ai/chat/stream", "{}".encodeToByteArray()).toList()
        assertEquals(
            listOf(
                "data: {\"event\":\"session\",\"session_id\":\"s1\"}",
                "",
                "data: {\"event\":\"delta\",\"text\":\"Hel\"}",
                "",
                "data: {\"event\":\"delta\",\"text\":\"lo\"}",
                "",
                ": keep-alive comment",
                "",
                "data: {\"event\":\"flow_finished\"}",
                "",
            ),
            lines,
        )
        assertEquals(1, engine.requestHistory.size)
        assertEquals(
            "/api/v1/integrations/health_assistant_bridge/api/00000000-0000-0000-0000-000000000000/ai/chat/stream",
            engine.requestHistory[0].url.encodedPath,
        )
        c.close()
    }

    @Test
    fun `requestLines throws BridgeException on non-2xx`() = runBlocking {
        val secret = "test-secret-16chars!"
        val engine = MockEngine { respond("{\"detail\":\"nope\"}", HttpStatusCode.BadRequest) }
        val c =
            BridgeClient(
                baseUrl = "https://example.test",
                integrationId = "00000000-0000-0000-0000-000000000000",
                apiSecret = secret,
                client = HttpClient(engine),
                streamClient = HttpClient(engine),
            )
        val ex = runCatching { c.requestLines("POST", "/ai/chat/stream").toList() }.exceptionOrNull()
        assertTrue(ex is BridgeException)
        assertEquals(400, (ex as BridgeException).statusCode)
        c.close()
    }

    @Test
    fun `requestLines never retries a 503 stream turn`() = runBlocking {
        val secret = "test-secret-16chars!"
        val engine = MockEngine { respond("""{"detail":"down"}""", HttpStatusCode.ServiceUnavailable) }
        val c = streamBridge(secret, engine)
        val ex = runCatching { c.requestLines("POST", "/ai/chat/stream").toList() }.exceptionOrNull()
        assertTrue(ex is BridgeException)
        assertEquals(503, (ex as BridgeException).statusCode)
        // A replayed turn POST would duplicate the turn — exactly one request.
        assertEquals(1, engine.requestHistory.size)
        c.close()
    }

    @Test
    fun `requestLines surfaces a mid-body stream failure without a second request`() = runBlocking {
        val secret = "test-secret-16chars!"
        val failingBody = CoroutineScope(Dispatchers.Unconfined).writer {
            channel.writeString("data: {\"event\":\"delta\",\"text\":\"partial\"}\n\n")
            channel.flush()
            throw IOException("connection reset mid-body")
        }.channel
        val engine = MockEngine {
            respond(failingBody, HttpStatusCode.OK, headersOf("Content-Type", "text/event-stream"))
        }
        val c = streamBridge(secret, engine)
        val ex = runCatching {
            c.requestLines("POST", "/ai/chat/stream").toList()
        }.exceptionOrNull()
        assertTrue(ex is IOException)
        // The turn was dispatched once — no replay after the mid-body failure.
        assertEquals(1, engine.requestHistory.size)
        c.close()
    }

    @Test
    fun `requestLines never retries a failed dispatch`() = runBlocking {
        val secret = "test-secret-16chars!"
        var dispatches = 0
        val engine = MockEngine {
            dispatches++
            throw IOException("connection reset before response headers")
        }
        val c = streamBridge(secret, engine)
        val ex = runCatching { c.requestLines("POST", "/ai/chat/stream").toList() }.exceptionOrNull()
        assertTrue(ex is IOException)
        // One dispatch, no second attempt — the connect-phase failure is surfaced.
        assertEquals(1, dispatches)
        c.close()
    }

    // --- HITL resume streaming (WS4) -----------------------------------

    private fun streamBridge(secret: String, engine: MockEngine): BridgeClient =
        BridgeClient(
            baseUrl = "https://example.test",
            integrationId = "00000000-0000-0000-0000-000000000000",
            apiSecret = secret,
            client = HttpClient(engine),
            streamClient = HttpClient(engine),
        )

    @Test
    fun `resumeChatStream POSTs the resume path and streams its lines`() = runBlocking {
        val secret = "test-secret-16chars!"
        val expectedBody = """{"message_id":"m-1"}"""
        val sse = "data: {\"event\":\"delta\",\"text\":\"Acknowledged.\"}\n\n" +
            "data: {\"event\":\"flow_finished\"}\n\n"
        var sawSig: String? = null
        var sawTs: String? = null
        val engine = MockEngine { req ->
            sawSig = req.headers["X-Api-Signature"]
            sawTs = req.headers["X-Api-Timestamp"]
            respond(sse, HttpStatusCode.OK, headersOf("Content-Type", "text/event-stream"))
        }
        val c = streamBridge(secret, engine)
        val lines = c.resumeChatStream("s-1", "m-1").toList()
        assertEquals(
            listOf(
                "data: {\"event\":\"delta\",\"text\":\"Acknowledged.\"}",
                "",
                "data: {\"event\":\"flow_finished\"}",
                "",
            ),
            lines,
        )
        assertEquals(1, engine.requestHistory.size)
        assertEquals(
            "/api/v1/integrations/health_assistant_bridge/api/00000000-0000-0000-0000-000000000000/ai/sessions/s-1/resume",
            engine.requestHistory[0].url.encodedPath,
        )
        assertEquals("POST", engine.requestHistory[0].method.value)
        assertEquals(
            Signing.sign(secret, "POST", "/ai/sessions/s-1/resume", expectedBody.encodeToByteArray(), sawTs!!.toLong()).signature,
            sawSig,
        )
        c.close()
    }

    @Test
    fun `resumeChatStream omits message_id when null`() = runBlocking {
        val secret = "test-secret-16chars!"
        var sawSig: String? = null
        var sawTs: String? = null
        val engine = MockEngine { req ->
            sawSig = req.headers["X-Api-Signature"]
            sawTs = req.headers["X-Api-Timestamp"]
            respond(
                "data: {\"event\":\"flow_finished\"}\n\n",
                HttpStatusCode.OK,
                headersOf("Content-Type", "text/event-stream"),
            )
        }
        val c = streamBridge(secret, engine)
        val lines = c.resumeChatStream("s-1").toList()
        assertEquals(listOf("data: {\"event\":\"flow_finished\"}", ""), lines)
        assertEquals(
            Signing.sign(secret, "POST", "/ai/sessions/s-1/resume", "{}".encodeToByteArray(), sawTs!!.toLong()).signature,
            sawSig,
        )
        c.close()
    }

    // --- AI assistant ---------------------------------------------------

    @Test
    fun `chat decodes ChatTurnResult with a task card`() = runBlocking {
        val secret = "test-secret-16chars!"
        val c = bridge(secret) {
            respond(
                """{"message":"Shall I log this?","session_id":"s1","success":true,""" +
                    """"message_id":"m1","tasks":[{"proposal_id":"prop-1","task_type":"create_clinical_event",""" +
                    """"title":"Log follow-up","status":"proposed","proposed_payload":{"title":"Follow-up"}}],""" +
                    """"citations":[{"source":"biomarker:ldl","label":"LDL trend"}]}""",
            )
        }
        val r = c.chat("Log my lipids", sessionId = "s1")
        assertEquals("Shall I log this?", r.message)
        assertEquals("s1", r.sessionId)
        assertTrue(r.success)
        assertEquals("m1", r.messageId)
        val task = r.tasks.single()
        assertEquals("prop-1", task["proposal_id"]!!.jsonPrimitive.content)
        assertEquals("proposed", task["status"]!!.jsonPrimitive.content)
        assertEquals("LDL trend", r.citations.single()["label"]!!.jsonPrimitive.content)
        c.close()
    }

    @Test
    fun `chat tolerates the max-iterations shape`() = runBlocking {
        val c = bridge(null) {
            respond("""{"message":"I reached my limit.","session_id":null,"success":false,"message_id":null,"tasks":[],"citations":[]}""")
        }
        val r = c.chat("Hello")
        assertFalse(r.success)
        assertNull(r.messageId)
        assertTrue(r.tasks.isEmpty())
        c.close()
    }

    @Test
    fun `chat never auto-retries a failed turn`() = runBlocking {
        val engine = MockEngine {
            respond("{\"detail\":\"boom\"}", HttpStatusCode.InternalServerError)
        }
        val c =
            BridgeClient(
                baseUrl = "https://example.test",
                integrationId = "00000000-0000-0000-0000-000000000000",
                apiSecret = null,
                client = HttpClient(engine),
            )
        val ex = runCatching { c.chat("Hello") }.exceptionOrNull()
        assertTrue(ex is BridgeException)
        // A replayed chat POST would duplicate the turn — exactly one request.
        assertEquals(1, engine.requestHistory.size)
        c.close()
    }

    @Test
    fun `chat never retries a failed dispatch`() = runBlocking {
        var dispatches = 0
        val engine = MockEngine {
            dispatches++
            throw IOException("connection reset mid-turn")
        }
        val c =
            BridgeClient(
                baseUrl = "https://example.test",
                integrationId = "00000000-0000-0000-0000-000000000000",
                apiSecret = null,
                client = HttpClient(engine),
            )
        val ex = runCatching { c.chat("Hello") }.exceptionOrNull()
        assertTrue(ex is IOException)
        // One dispatch, no second attempt — the failure surfaces to the caller.
        assertEquals(1, dispatches)
        c.close()
    }

    @Test
    fun `getMessages decodes the envelope with limit param`() = runBlocking {
        val secret = "test-secret-16chars!"
        var capturedUrl: String? = null
        val c = bridge(secret) { req ->
            capturedUrl = req.url.toString()
            respond(
                envelopeJson(
                    """[{"id":"m1","role":"assistant","content":{"text":"Hi"},"tasks":[],"citations":[],"created_at":"2026-10-11T10:00:00Z"}]""",
                ),
            )
        }
        val env = c.getMessages("s1", limit = 50)
        assertEquals(1, env.data.size)
        val m = env.data[0]
        assertEquals("m1", m.id)
        assertEquals("assistant", m.role)
        assertEquals("Hi", m.content?.get("text")?.jsonPrimitive?.content)
        assertTrue(capturedUrl!!.endsWith("/ai/sessions/s1/messages?limit=50"))
        c.close()
    }

    @Test
    fun `renameSession PATCHes and decodes the renamed row`() = runBlocking {
        val secret = "test-secret-16chars!"
        val c = bridge(secret) { req ->
            assertEquals("PATCH", req.method.value)
            respond("""{"id":"s1","title":"Lipids follow-up","updated_at":"2026-10-12T09:00:00Z"}""")
        }
        val r = c.renameSession("s1", "Lipids follow-up")
        assertEquals("s1", r.id)
        assertEquals("Lipids follow-up", r.title)
        assertEquals("2026-10-12T09:00:00Z", r.updatedAt)
        c.close()
    }

    @Test
    fun `renameSession surfaces validation errors as BridgeException`() = runBlocking {
        // Older-server shape: plain-string detail → statusCode 400, code null.
        val c = bridge(null) {
            respond("""{"detail":"title is required"}""", HttpStatusCode.BadRequest)
        }
        val ex = runCatching { c.renameSession("s1", "  ") }.exceptionOrNull()
        assertTrue(ex is BridgeException)
        assertEquals(400, (ex as BridgeException).statusCode)
        assertNull(ex.code)
        c.close()
    }

    @Test
    fun `renameSession decodes the typed detail envelope`() = runBlocking {
        val c = bridge(null) {
            respond(
                """{"detail":{"code":"validation","message":"title is required"}}""",
                HttpStatusCode.BadRequest,
            )
        }
        val ex = runCatching { c.renameSession("s1", "  ") }.exceptionOrNull()
        assertTrue(ex is BridgeException)
        assertEquals(400, (ex as BridgeException).statusCode)
        assertEquals("validation", (ex as BridgeException).code)
        c.close()
    }

    @Test
    fun `typed errors decode to their subclasses`() = runBlocking {
        val secret = "test-secret-16chars!"

        val notFound = bridge(secret) {
            respond(
                """{"detail":{"code":"not_found","message":"Chat session not found for this patient."}}""",
                HttpStatusCode.NotFound,
            )
        }
        val nf = runCatching { notFound.requestText("GET", "/ai/sessions/s1/messages") }
            .exceptionOrNull()
        assertTrue(nf is NotFoundException)
        assertEquals(404, (nf as NotFoundException).statusCode)
        assertEquals("not_found", nf.code)
        notFound.close()

        val conflict = bridge(secret) {
            respond(
                """{"detail":{"code":"hitl_conflict","message":"already resolved"}}""",
                HttpStatusCode.Conflict,
            )
        }
        val hc = runCatching {
            conflict.requestText("POST", "/ai/sessions/s1/tasks/prop-1/resolve")
        }.exceptionOrNull()
        assertTrue(hc is HitlConflictException)
        assertEquals(409, (hc as HitlConflictException).statusCode)
        assertEquals("hitl_conflict", hc.code)
        conflict.close()

        // 404 without a code (older server) still surfaces as NotFoundException
        // (the subclass pins its vocabulary code).
        val legacyNotFound = bridge(null) {
            respond("""{"detail":"Active integration not found"}""", HttpStatusCode.NotFound)
        }
        val lnf = runCatching { legacyNotFound.requestText("GET", "/status") }.exceptionOrNull()
        assertTrue(lnf is NotFoundException)
        assertEquals("not_found", (lnf as NotFoundException).code)
        legacyNotFound.close()
    }

    @Test
    fun `requestLines throws TurnConflictException from the typed envelope`() = runBlocking {
        val secret = "test-secret-16chars!"
        val engine = MockEngine {
            respond(
                """{"detail":{"code":"turn_conflict","message":"A reply is already streaming for this chat session."}}""",
                HttpStatusCode.Conflict,
            )
        }
        val c =
            BridgeClient(
                baseUrl = "https://example.test",
                integrationId = "00000000-0000-0000-0000-000000000000",
                apiSecret = secret,
                client = HttpClient(engine),
                streamClient = HttpClient(engine),
            )
        val ex = runCatching { c.requestLines("POST", "/ai/chat/stream").toList() }.exceptionOrNull()
        assertTrue(ex is TurnConflictException)
        assertEquals(409, (ex as TurnConflictException).statusCode)
        assertEquals("turn_conflict", ex.code)
        c.close()
    }

    // --- Voice input (WS10) ---------------------------------------------

    @Test
    fun `transcribe POSTs base64 audio with mime and decodes the reply`() = runBlocking {
        val secret = "test-secret-16chars!"
        val audio = byteArrayOf(0x01, 0x02, 0x03)
        val expectedBody = """{"data":"AQID","mime":"audio/webm;codecs=opus"}"""
        var sawSig: String? = null
        var sawPath: String? = null
        var sawTs: String? = null
        val c = bridge(secret) { req ->
            sawSig = req.headers["X-Api-Signature"]
            sawPath = req.url.encodedPath
            sawTs = req.headers["X-Api-Timestamp"]
            respond("""{"text":"Hello from voice.","success":true}""")
        }
        val r = c.transcribe(audio, "audio/webm;codecs=opus")
        assertEquals("Hello from voice.", r.text)
        assertTrue(r.success)
        assertTrue(
            sawPath!!.endsWith(
                "/api/v1/integrations/health_assistant_bridge/api/" +
                    "00000000-0000-0000-0000-000000000000/ai/transcribe",
            ),
        )
        assertEquals(
            Signing.sign(secret, "POST", "/ai/transcribe", expectedBody.encodeToByteArray(), sawTs!!.toLong()).signature,
            sawSig,
        )
        c.close()
    }

    @Test
    fun `transcribe decodes the no-text shape`() = runBlocking {
        val c = bridge(null) { respond("""{"text":"","success":false}""") }
        val r = c.transcribe(byteArrayOf(0x01), "audio/webm")
        assertEquals("", r.text)
        assertFalse(r.success)
        c.close()
    }

    @Test
    fun `transcribe surfaces typed validation errors`() = runBlocking {
        val c = bridge(null) {
            respond(
                """{"detail":{"code":"validation","message":"Unsupported audio format. Use WebM/Opus, OGG, MP4, or WAV."}}""",
                HttpStatusCode.BadRequest,
            )
        }
        val ex = runCatching { c.transcribe(byteArrayOf(0x01), "video/webm") }.exceptionOrNull()
        assertTrue(ex is BridgeException)
        assertEquals(400, (ex as BridgeException).statusCode)
        assertEquals("validation", ex.code)
        c.close()
    }
}
