pluginManagement {
    repositories {
        gradlePluginPortal()
        mavenCentral()
    }
}

dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        mavenCentral()
    }
}

// The pure wire models live in a separate multiplatform included build
// (C1 / B-lite v2); dependency substitution resolves
// io.healthassistant:bridge-models from here.
includeBuild("../bridge-models")

rootProject.name = "kotlin-sdk"

// The wrapper lives in this directory, so a standalone `./gradlew` makes this
// the root project. `:kotlin-sdk:test` is the path the app's composite build
// uses for this build; the alias project keeps that path valid standalone too
// (it delegates to the root test task) without changing the app's composite.
include(":kotlin-sdk")
project(":kotlin-sdk").projectDir = file("acceptance-alias")
