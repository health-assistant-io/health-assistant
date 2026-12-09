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
