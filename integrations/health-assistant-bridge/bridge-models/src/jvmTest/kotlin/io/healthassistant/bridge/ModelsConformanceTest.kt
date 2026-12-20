package io.healthassistant.bridge

// Conformance runner for the generated bridge-models layer (B1.4).
//
// The same schema/fixtures.json the Python and TypeScript runners consume is
// read in place. Every component must carry a `decode` fixture and decode
// through its entry in the generated ConformanceRegistry; a component whose
// registry entry is missing, or whose fixture vanished, fails here rather than
// shrinking the wall silently.

import io.healthassistant.bridge.models.ConformanceRegistry
import java.io.File
import kotlinx.serialization.KSerializer
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNotNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test

class ModelsConformanceTest {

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

    private fun conformance(): JsonObject =
        fixtures["conformance"]!!.jsonObject["components"]!!.jsonObject

    private fun isOpaque(component: JsonObject): Boolean =
        component["x-sdk-opaque"]?.jsonPrimitive?.booleanOrNull == true

    private fun decode(name: String, payload: kotlinx.serialization.json.JsonElement): Any {
        val serializer = ConformanceRegistry.serializers[name]
        assertNotNull(serializer, "$name has no serializer in the generated registry")
        @Suppress("UNCHECKED_CAST")
        val typed = serializer as KSerializer<Any>
        return json.decodeFromString(typed, payload.toString())
    }

    @Test
    fun `registry covers exactly the schema components`() {
        assertEquals(components().size, ConformanceRegistry.serializers.size)
        assertEquals(components().keys, ConformanceRegistry.serializers.keys)
        assertEquals(
            components().size,
            ConformanceRegistry.typedCount +
                components().values.count { isOpaque(it.jsonObject) },
        )
    }

    @Test
    fun `every component has a conformance decode fixture`() {
        assertEquals(components().keys, conformance().keys)
        for (name in components().keys) {
            val entry = conformance()[name]!!.jsonObject
            assertTrue(entry.containsKey("decode"), "$name has no conformance decode fixture")
            assertNotNull(entry["level"], "$name has no conformance level")
        }
    }

    @Test
    fun `every typed component decodes its fixture`() {
        var covered = 0
        for ((name, component) in components()) {
            val registryEntry = ConformanceRegistry.serializers[name]
            if (registryEntry == null) {
                assertTrue(isOpaque(component.jsonObject), "$name has no serializer but is not opaque")
                continue
            }
            val payload = conformance()[name]!!.jsonObject["decode"]!!
            assertNotNull(decode(name, payload), "$name decoded to null")
            covered++
        }
        assertEquals(ConformanceRegistry.typedCount, covered)
    }

    @Test
    fun `catalog response ignores unknown response fields`() {
        val payload = conformance()["CatalogResponse"]!!.jsonObject["decode"]!!.jsonObject
        val extended = JsonObject(payload + mapOf("futureField" to JsonPrimitive("ignored")))
        assertNotNull(decode("CatalogResponse", extended))
    }
}
