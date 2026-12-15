package io.healthassistant.bridge

// B1.2 compatibility wall: the 43 pre-generation model names still compile and
// round-trip through kotlinx.serialization exactly as the pinned app uses them.
// These are the typealias stubs emitted into LegacyAliases.kt; if an alias is
// dropped or a generated field is renamed/tightened, this test fails before a
// downstream app bump does.

import io.healthassistant.bridge.models.ClinicalEventSummary
import io.healthassistant.bridge.models.CodeableConceptCoding
import io.healthassistant.bridge.models.DeviceRegistrationRequest
import kotlinx.serialization.KSerializer
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test

class LegacyNamesTest {

    private val json = Json {
        ignoreUnknownKeys = true
        encodeDefaults = false
    }

    private fun <T> roundTrip(serializer: KSerializer<T>, value: T): T {
        val text = json.encodeToString(serializer, value)
        return json.decodeFromString(serializer, text)
    }

    private fun medication(id: String = "m1") = Medication(
        id = id,
        status = "ACTIVE",
        intent = "order",
        code = mapOf("text" to JsonPrimitive("Ferrous sulfate")),
        startDate = "2026-10-01",
        dosage = "1 tablet daily",
        frequency = buildJsonObject { put("repeat", JsonPrimitive("1d")) },
        reason = "Iron deficiency",
        examinationId = "e1",
    )

    private fun allergy(id: String = "a1") = Allergy(
        id = id,
        clinicalStatus = "ACTIVE",
        category = "MEDICATION",
        code = mapOf("text" to JsonPrimitive("Penicillin")),
        reactions = JsonPrimitive("rash"),
    )

    private fun vaccine(id: String = "v1") = Vaccine(
        id = id,
        status = "completed",
        vaccineCode = mapOf("text" to JsonPrimitive("Influenza")),
        administeredAt = "2026-07-15",
    )

    private fun doctor(id: String = "d1") = Doctor(
        id = id,
        name = "Dr. House",
        specialty = "Cardiology",
        telecom = JsonPrimitive("house@example.com"),
    )

    private fun clinicalEvent(id: String = "ce1") = ClinicalEvent(
        id = id,
        patientId = "p1",
        typeName = "Condition",
        status = "ACTIVE",
        title = "Hypertension",
    )

    private fun envelope(id: String = "n1") = NotificationEnvelope(
        id = id,
        title = "Serum iron recovered",
        body = "Back in range",
        type = "biomarker_threshold",
        severity = "info",
        payload = buildJsonObject { put("value", 12.0) },
    )

    @Test
    fun `every legacy name constructs and round-trips`() {
        val model = medication()
        val concept = CodeableConcept(
            coding = listOf(Coding(system = "http://loinc.org", code = "8867-4", display = "Heart rate")),
            text = "Heart rate",
        )
        val values: List<Pair<KSerializer<*>, Any>> = listOf(
            ReadEnvelope.serializer(Medication.serializer()) to
                ReadEnvelope(data = listOf(model), cursor = "next", cachedAt = "2026-10-16T09:24:00Z"),
            BridgeStatus.serializer() to BridgeStatus(
                status = "active",
                serverTime = 1_794_936_000L,
                integrationId = "i1",
                latestSdks = mapOf("kotlin" to "2.0.0"),
                frontendBaseUrl = "http://localhost:3000",
                serverVersion = "1.7.0",
                bridgeFeatures = listOf("ai_assistant"),
            ),
            MetricMappingRequest.serializer() to MetricMappingRequest(name = "Serum iron", code = "iron"),
            MapRequestPayload.serializer() to MapRequestPayload(listOf(MetricMappingRequest(name = "Serum iron"))),
            MappedMetric.serializer() to MappedMetric(
                originalName = "Serum iron",
                action = "create_new",
                newBiomarkerName = "Ferritin",
                newBiomarkerCodingSystem = "loinc",
            ),
            MapResponsePayload.serializer() to MapResponsePayload(
                listOf(MappedMetric(originalName = "Serum iron", action = "map_to_existing")),
            ),
            ReferenceRange.serializer() to ReferenceRange(low = 10.0, high = 30.0),
            ClientRecord.serializer() to ClientRecord(
                type = "quantitative",
                code = "8867-4",
                codingSystem = "loinc",
                name = "Heart rate",
                value = 60.0,
                valueCodeableConcept = concept,
                referenceRange = ReferenceRange(low = 50.0, high = 100.0),
                externalId = "hr-1",
            ),
            ClientExaminationRecord.serializer() to ClientExaminationRecord(
                id = "ce-1",
                labName = "Lab",
                diagnoses = listOf("Anemia"),
                records = listOf(
                    ClientRecord(type = "quantitative", name = "Hemoglobin", value = 13.0),
                ),
            ),
            SyncPayload.serializer() to SyncPayload(
                clientVersion = "2.0.0",
                sourceSystem = "android",
                records = listOf(ClientRecord(type = "quantitative", name = "Heart rate", value = 60.0)),
            ),
            SyncOutcomeCount.serializer() to SyncOutcomeCount(code = "ok", count = 2),
            SyncResponse.serializer() to SyncResponse(
                success = true,
                metricsSynced = 2,
                rejected = listOf(SyncOutcomeCount(code = "bad", count = 1)),
            ),
            DocumentSummary.serializer() to DocumentSummary(
                id = "doc1",
                filename = "panel.pdf",
                progress = 100,
                fileSize = 482_133L,
                examinationId = "e1",
            ),
            BiomarkerSummary.serializer() to BiomarkerSummary(
                id = "b1",
                name = "Heart rate",
                code = "8867-4",
                isTelemetry = true,
            ),
            ObservationPoint.serializer() to ObservationPoint(
                id = "o1",
                code = concept,
                valueQuantity = Quantity(value = 60.0, unit = "{beats}/min"),
                biomarkerSlug = "heart-rate",
                biomarkerValueType = "quantitative",
            ),
            CodeableConcept.serializer() to concept,
            Coding.serializer() to Coding(system = "http://loinc.org", code = "8867-4", display = "Heart rate"),
            Quantity.serializer() to Quantity(value = 60.0, unit = "{beats}/min"),
            ExaminationSummary.serializer() to ExaminationSummary(
                id = "e1",
                examinationDate = "2026-09-30",
                diagnoses = listOf("Anemia"),
                observationCount = 12,
            ),
            ExaminationObservation.serializer() to ExaminationObservation(
                id = "o1",
                code = concept,
                referenceRange = ReferenceRange(low = 50.0, high = 100.0),
                biomarkerId = "b1",
            ),
            ExaminationClinicalEvent.serializer() to ExaminationClinicalEvent(
                id = "ce1",
                title = "Hypertension",
                status = "ACTIVE",
                reason = "Follow-up",
            ),
            ExaminationDetail.serializer() to ExaminationDetail(
                id = "e1",
                observations = listOf(ExaminationObservation(id = "o1")),
                doctors = listOf(doctor()),
                medications = listOf(model),
                clinicalEvents = listOf(ExaminationClinicalEvent(id = "ce1")),
            ),
            DocumentText.serializer() to DocumentText(
                id = "doc1",
                extractedText = "# Report",
                status = "completed",
                truncated = true,
            ),
            Medication.serializer() to model,
            Allergy.serializer() to allergy(),
            Vaccine.serializer() to vaccine(),
            ClinicalEvent.serializer() to clinicalEvent(),
            Doctor.serializer() to doctor(),
            DeleteResult.serializer() to DeleteResult(id = "m1", deleted = true),
            NotificationItem.serializer() to NotificationItem(
                recipientId = "r1",
                status = "unread",
                notification = envelope(),
            ),
            NotificationEnvelope.serializer() to envelope(),
            UnreadCount.serializer() to UnreadCount(unreadCount = 3),
            ReadAllResult.serializer() to ReadAllResult(status = "success", markedRead = 2),
            StatusAck.serializer() to StatusAck(status = "success"),
            NotificationKind.serializer() to NotificationKind(
                kindId = "channel:PUSH",
                label = "Push",
                mutable = true,
                group = "clinical",
                enabled = true,
            ),
            PreferenceToggleResult.serializer() to PreferenceToggleResult(
                status = "success",
                kindId = "channel:PUSH",
                enabled = false,
            ),
            NotificationTrigger.serializer() to NotificationTrigger(
                id = "t1",
                ruleType = "biomarker_threshold",
                biomarkerId = "b1",
                operator = "<",
                value = 10.0,
                enabled = true,
                cooldownMinutes = 60,
            ),
            MobilePushTarget.serializer() to MobilePushTarget(
                id = "t1",
                userId = "u1",
                deviceId = "d1",
                platform = "unifiedpush",
                endpointUrlMasked = "https://ntfy.example/…",
                isActive = true,
            ),
            DeviceRegistration.serializer() to DeviceRegistration(
                deviceId = "d1",
                platform = "unifiedpush",
                endpointUrl = "https://ntfy.example/secret",
            ),
            ChatTurnResult.serializer() to ChatTurnResult(
                message = "Logged.",
                sessionId = "s1",
                success = true,
                tasks = listOf(buildJsonObject { put("id", JsonPrimitive("task-1")) }),
                citations = emptyList(),
            ),
            ChatMessage.serializer() to ChatMessage(
                id = "msg1",
                role = "assistant",
                content = buildJsonObject { put("text", JsonPrimitive("Hi")) },
                createdAt = "2026-10-16T09:30:00Z",
            ),
            SessionRenameResult.serializer() to SessionRenameResult(id = "s1", title = "Sleep"),
            TranscriptionResult.serializer() to TranscriptionResult(text = "hello", success = true),
        )

        assertEquals(43, values.size, "the legacy name wall must cover all 43 names")
        for ((serializer, value) in values) {
            @Suppress("UNCHECKED_CAST")
            val parsed = roundTrip(serializer as KSerializer<Any>, value)
            // Structural equality covers every nullable/optional field; a lost
            // default or dropped field changes the decoded value.
            assertEquals(value, parsed)
        }
    }

    @Test
    fun `nullable and optional fields decode from their snake_case wire keys`() {
        // Decoding hand-written app payloads (not our own encoder) is what
        // catches a wrong @SerialName on an optional field.
        val allergy = json.decodeFromString(
            Allergy.serializer(),
            """{"id":"a1","clinical_status":"ACTIVE","onset_date":"2026-01-01","last_occurrence":null}""",
        )
        assertEquals("ACTIVE", allergy.clinicalStatus)
        assertEquals("2026-01-01", allergy.onsetDate)
        assertNull(allergy.lastOccurrence)

        val vaccine = json.decodeFromString(
            Vaccine.serializer(),
            """{"id":"v1","vaccine_code":{"text":"Flu"},"administered_at":"2026-07-15"}""",
        )
        assertEquals("Flu", vaccine.vaccineCode["text"]?.jsonPrimitive?.content)
        assertEquals("2026-07-15", vaccine.administeredAt)

        val medication = json.decodeFromString(
            Medication.serializer(),
            """{"id":"m1","start_date":"2026-10-01","examination_id":"e1"}""",
        )
        assertEquals("2026-10-01", medication.startDate)
        assertEquals("e1", medication.examinationId)

        val target = json.decodeFromString(
            MobilePushTarget.serializer(),
            """{"id":"t1","user_id":"u1","device_id":"d1","platform":"fcm","endpoint_url":"https://x","is_active":true}""",
        )
        assertEquals("https://x", target.endpointUrlMasked)
        assertTrue(target.isActive)

        val registration = json.decodeFromString(
            DeviceRegistration.serializer(),
            """{"device_id":"d1","platform":"fcm","endpoint_url":"token","app_version":null}""",
        )
        assertEquals("token", registration.endpointUrl)
        assertNull(registration.appVersion)
    }

    @Test
    fun `app call-site field types still line up`() {
        // Mirrors the pinned app's cache/model bridges: nullable cache columns
        // assign into the SDK models, and the JSONB blobs keep their concrete
        // Kotlin shapes (Map for CodeableConcept-ish rows, JsonElement for the
        // free-form timing/reaction blobs).
        val nullableStatus: String? = "unread"
        val nullableSource: String? = "rule"
        val nullableType: String? = "biomarker_threshold"
        val nullableCategory: String? = null
        val nullableSeverity: String? = "info"
        val item = NotificationItem(
            recipientId = "r1",
            status = nullableStatus,
            notification = NotificationEnvelope(
                id = "n1",
                title = "Hi",
                source = nullableSource,
                type = nullableType,
                category = nullableCategory,
                severity = nullableSeverity,
            ),
        )
        assertEquals("unread", item.status)
        assertEquals("rule", item.notification?.source)

        val nullableDiagnoses: List<String>? = ExaminationSummary(id = "e1").diagnoses
        assertEquals(null, nullableDiagnoses)

        val detail = ExaminationDetail(
            id = "e1",
            observations = null,
            doctors = null,
            medications = null,
            clinicalEvents = null,
        )
        val observations: List<ExaminationObservation>? = detail.observations
        assertEquals(null, observations)

        val code: Map<String, kotlinx.serialization.json.JsonElement> =
            Medication(id = "m1").code
        assertEquals(emptyMap<String, kotlinx.serialization.json.JsonElement>(), code)
        val frequency: kotlinx.serialization.json.JsonElement? = Medication(id = "m1").frequency
        assertEquals(null, frequency)

        val masked: String = MobilePushTarget(
            id = "t1",
            userId = "u1",
            deviceId = "d1",
            platform = "unifiedpush",
            endpointUrlMasked = "https://ntfy.example/…",
        ).endpointUrlMasked
        assertEquals("https://ntfy.example/…", masked)
    }

    @Test
    fun `the three no-same-name aliases point at the generated components`() {
        val coding: CodeableConceptCoding = Coding(code = "8867-4")
        assertEquals("8867-4", coding.code)

        val event: ClinicalEventSummary = ClinicalEvent(id = "ce1", title = "Hypertension")
        assertEquals("ce1", event.id)

        val registration: DeviceRegistrationRequest =
            DeviceRegistration(deviceId = "d1", platform = "fcm", endpointUrl = "token")
        assertEquals("token", registration.endpointUrl)
    }
}
