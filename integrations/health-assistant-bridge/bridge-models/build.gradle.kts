// Health Assistant Bridge — pure wire models (multiplatform).
// Extracted from the JVM-only kotlin-sdk (C1 / B-lite v2) so `shared` can use
// the same model types from commonMain. Same package and names as before; no
// API or wire change. kotlinx-serialization is the only dependency.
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
    }
}
