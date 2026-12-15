package io.healthassistant.bridge

// Schema conformance wall (plan 32 ADR-0040 D11 — the bridge goes
// schema-first). Since B1.2 the Kotlin model layer is generated from the
// schema, so this test no longer carries a hand list or a coverage floor:
// it decodes every component example through the generated
// `ConformanceRegistry`, whose size must equal the schema component count.
// SigningParityTest and BridgeClientTest remain the transport walls.

import io.healthassistant.bridge.models.ConformanceRegistry
import java.io.File
import kotlinx.serialization.KSerializer
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNotNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test

class SchemaConformanceTest {

    // Same parsing config as the client (BridgeClient.json) — the wall runs
    // under production parsing semantics, not stricter test settings.
    private val json = Json {
        ignoreUnknownKeys = true
        encodeDefaults = false
    }

    private fun repoRoot(): File {
        var dir = File(System.getProperty("user.dir"))
        repeat(6) {
            if (File(dir, "backend/app/extensions/builtin/health_assistant_bridge/schema").isDirectory) {
                return dir
            }
            dir = dir.parentFile ?: throw IllegalStateException("repo root not found")
        }
        throw IllegalStateException("repo root not found")
    }

    private val schemaDir =
        File(repoRoot(), "backend/app/extensions/builtin/health_assistant_bridge/schema")

    private val schema: JsonObject =
        Json.parseToJsonElement(File(schemaDir, "bridge-api.schema.json").readText()).jsonObject

    private val fixtures: JsonObject =
        Json.parseToJsonElement(File(schemaDir, "fixtures.json").readText()).jsonObject

    private fun components(): JsonObject = schema["components"]!!.jsonObject

    private fun typedComponentCount(): Int =
        components().values.count {
            it.jsonObject["x-sdk"]?.jsonPrimitive?.booleanOrNull == true
        }

    private fun opaqueComponentCount(): Int =
        components().values.count {
            it.jsonObject["x-sdk-opaque"]?.jsonPrimitive?.booleanOrNull == true
        }

    private fun componentExampleEntries(): List<Triple<String, String, String?>> {
        // (route, responseComponent, requestComponent) — the fixture wall
        // entries, mirrored from fixtures.json's componentExamples.
        val entries = fixtures["componentExamples"]!!.jsonArray.map { el ->
            val o = el.jsonObject
            Triple(
                o["route"]!!.jsonPrimitive.content,
                o["responseComponent"]!!.jsonPrimitive.content,
                o["requestComponent"]?.jsonPrimitive?.content,
            )
        }
        return entries
    }

    @Test
    fun `schema and fixtures are present and versioned`() {
        assertEquals(1, schema["schemaVersion"]!!.jsonPrimitive.content.toInt())
        assertNotNull(fixtures["componentExamples"])
        assertTrue(fixtures["errors"]!!.jsonArray.isNotEmpty())
        assertTrue(fixtures["stream"]!!.jsonObject["frames"]!!.jsonArray.isNotEmpty())
    }

    @Test
    fun `generated registry covers every schema component`() {
        // The registry is generated with one entry per component (null for the
        // opaque StreamFrame); a dropped component must fail here rather than
        // shrink the wall silently.
        assertEquals(components().size, ConformanceRegistry.serializers.size)
        assertEquals(
            components().size,
            ConformanceRegistry.typedCount + opaqueComponentCount(),
        )
        assertEquals(typedComponentCount(), ConformanceRegistry.typedCount)
        assertEquals(components().keys, ConformanceRegistry.serializers.keys)
    }

    @Test
    fun `every generated model deserializes its schema example`() {
        var covered = 0
        for ((name, element) in components()) {
            val serializer = ConformanceRegistry.serializers[name] ?: continue
            val example = element.jsonObject["examples"]!!.jsonArray.first()
            @Suppress("UNCHECKED_CAST")
            val typed = serializer as KSerializer<Any>
            val decoded = json.decodeFromString(typed, example.toString())
            assertNotNull(decoded, "$name decoded to null")
            covered++
        }
        // No literal floor: the registry and the schema examples are the gate.
        assertEquals(ConformanceRegistry.typedCount, covered)
    }

    @Test
    fun `device registration payload deserializes`() {
        val entry = componentExampleEntries().firstOrNull {
            it.third == "DeviceRegistrationRequest"
        }
        assertNotNull(entry, "DeviceRegistrationRequest fixture entry missing")
        val routeEntry = fixtures["routes"]!!.jsonObject[entry!!.first]!!.jsonObject
        val requestExample = routeEntry["requestExample"]!!.jsonObject
        val registration = json.decodeFromString(
            DeviceRegistration.serializer(),
            requestExample.toString(),
        )
        assertEquals(registration.platform, requestExample["platform"]!!.jsonPrimitive.content)
    }

    @Test
    fun `typed error fixtures decode through BridgeException`() {
        val liveCodes = schema["errors"]!!.jsonObject["codes"]!!.jsonObject.keys
        for (error in fixtures["errors"]!!.jsonArray) {
            val o = error.jsonObject
            val body = o["body"]!!.jsonObject
            val exception = BridgeException.from(
                o["status"]!!.jsonPrimitive.content.toInt(),
                body.toString(),
            )
            if (o["typed"]!!.jsonPrimitive.content == "true") {
                val code = body["detail"]!!.jsonObject["code"]!!.jsonPrimitive.content
                assertEquals(code, exception.code)
                assertTrue(code in liveCodes, "fixture code $code not in the schema vocabulary")
                // The typed subclasses stay pinned to their codes.
                when (code) {
                    "turn_conflict" -> assertTrue(exception is TurnConflictException)
                    "hitl_conflict" -> assertTrue(exception is HitlConflictException)
                    "not_found" -> assertTrue(exception is NotFoundException)
                    else -> {}
                }
            } else {
                assertEquals(null, exception.code)
            }
        }
    }

    @Test
    fun `stream fixture frames carry the closed event vocabulary`() {
        val served = schema["sse"]!!.jsonObject["eventNames"]!!.jsonArray
            .map { it.jsonPrimitive.content }.toSet()
        for (frame in fixtures["stream"]!!.jsonObject["frames"]!!.jsonArray) {
            val o = frame.jsonObject
            val event = o["event"]!!.jsonPrimitive.content
            if (event == "keep-alive") {
                assertTrue(o["line"]!!.jsonPrimitive.content.startsWith(":"))
                continue
            }
            assertTrue(event in served, "frame event $event not in the schema vocabulary")
            assertTrue(o["line"]!!.jsonPrimitive.content.startsWith("data: "))
        }
    }
}
