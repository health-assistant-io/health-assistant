// Health Assistant Bridge — pure wire models (multiplatform).
// Extracted from the JVM-only kotlin-sdk (C1 / B-lite v2) so `shared` can use
// the same model types from commonMain. Same package and names as before; no
// API or wire change. kotlinx-serialization is the only dependency.
//
// B1.2: the model layer is generated from bridge-api.schema.json by
// scripts/generate_kotlin_models.py. `verifyGeneratedModels` regenerates into
// build/ and diffs against the committed output, so a hand edit (or a schema
// change without regeneration) fails the build.
plugins {
    kotlin("multiplatform") version "2.3.20"
    kotlin("plugin.serialization") version "2.3.20"
}

group = "io.healthassistant"
version = "0.6.0"

kotlin {
    jvm {
        compilerOptions {
            jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_11)
        }
    }
    linuxX64()

    sourceSets {
        commonMain.dependencies {
            api("org.jetbrains.kotlinx:kotlinx-serialization-json:1.11.0")
        }
        commonTest.dependencies {
            implementation(kotlin("test"))
        }
        val jvmTest by getting {
            dependencies {
                implementation(kotlin("test"))
                implementation("org.junit.jupiter:junit-jupiter:5.10.2")
            }
        }
    }
}

tasks.named<Test>("jvmTest") {
    useJUnitPlatform()
}

// --- Generated-model gate ---------------------------------------------------
//
// Regenerate the layer into build/generated-kotlin-models and diff it against
// the committed sources. The directory structure mirrors bridge-models/src so
// a single walk compares every generated file (models, enums, registry and the
// legacy alias stubs).
val generatedModelsDir = layout.buildDirectory.dir("generated-kotlin-models")

val generateKotlinModels by tasks.registering(Exec::class) {
    description = "Regenerate the Kotlin bridge models into build/."
    workingDir = projectDir.parentFile
    commandLine(
        "python3",
        "scripts/generate_kotlin_models.py",
        "--out",
        generatedModelsDir.get().asFile.absolutePath,
    )
}

tasks.register("verifyGeneratedModels") {
    group = "verification"
    description = "Fail when the committed Kotlin models differ from the schema output."
    dependsOn(generateKotlinModels)
    doLast {
        val outDir = generatedModelsDir.get().asFile
        val committed = projectDir.resolve("src")
        val generated = outDir.walkTopDown().filter { it.isFile }.toList()
        check(generated.isNotEmpty()) { "generate_kotlin_models.py produced no files" }
        val expectedPaths = generated.map { it.relativeTo(outDir).path }.toSet()
        val drift = generated.filter { file ->
            val expected = committed.resolve(file.relativeTo(outDir))
            !expected.isFile || expected.readText() != file.readText()
        }
        if (drift.isNotEmpty()) {
            throw GradleException(
                "generated Kotlin models drifted: " +
                    drift.joinToString { it.relativeTo(outDir).path } +
                    " — run `python3 scripts/generate_kotlin_models.py` and commit",
            )
        }
        // The generated package must contain only generated files: an extra
        // hand-written model there is a second wire copy that bypasses the wall.
        val watchedDirs = expectedPaths
            .map { committed.resolve(it).parentFile }
            .distinct()
        val extra = watchedDirs
            .flatMap { dir -> dir.listFiles()?.filter { it.isFile }.orEmpty() }
            .map { it.relativeTo(committed).path }
            .filter { it !in expectedPaths }
        if (extra.isNotEmpty()) {
            throw GradleException(
                "unexpected files in the generated Kotlin package: " +
                    extra.joinToString() +
                    " — delete them or move them out of the generated package",
            )
        }
        println("verifyGeneratedModels OK (${generated.size} generated files)")
    }
}

// `check` (and therefore CI) runs the regeneration gate too.
tasks.named("check") {
    dependsOn("verifyGeneratedModels")
}
