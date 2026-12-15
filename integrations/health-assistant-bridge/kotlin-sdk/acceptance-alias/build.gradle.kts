// Task-path alias — see settings.gradle.kts.
//
// The wrapper lives in kotlin-sdk/, so a standalone `./gradlew` roots the build
// here (project `:`). The app's composite build addresses the SDK as
// `:kotlin-sdk:test`; this project makes that exact path valid standalone by
// delegating to the real root `test` task (it compiles and tests the same
// sources once — no duplicate source set).
tasks.register("test") {
    dependsOn(rootProject.tasks.named("test"))
}
