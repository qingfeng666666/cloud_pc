plugins { id("com.android.application") }
android {
    namespace = "com.cloudpc.management"
    compileSdk = 36
    buildToolsVersion = "36.0.0"
    defaultConfig {
        applicationId = "com.cloudpc.management"
        minSdk = 28
        targetSdk = 36
        versionCode = 25
        versionName = "1.0.24"
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    sourceSets.getByName("main").java.srcDir(rootProject.file("../../gamepad_bridge/android/src"))
    buildFeatures { buildConfig = true }
}

dependencies {
 implementation("androidx.media3:media3-exoplayer:1.5.1")
 implementation("androidx.media3:media3-ui:1.5.1")
}
