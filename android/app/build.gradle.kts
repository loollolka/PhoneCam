plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "app.phonecam"
    compileSdk = 35

    defaultConfig {
        applicationId = "app.phonecam"
        minSdk = 26
        targetSdk = 35
        versionCode = 2
        versionName = "1.1.0"
        resourceConfigurations += listOf("en", "ru")
    }
    buildTypes {
        release {
            isMinifyEnabled = false
            // Signed with the debug key of the PC that builds it, so no key has to be kept in the project.
            // An APK from another PC has another key: remove the installed app before installing it.
            signingConfig = signingConfigs.getByName("debug")
            vcsInfo.include = false
        }
    }
    dependenciesInfo {
        includeInApk = false
        includeInBundle = false
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
    testOptions {
        unitTests {
            isIncludeAndroidResources = true
            all { it.systemProperty("shots", providers.gradleProperty("shots").getOrElse("")) }
        }
    }
}

dependencies {
    implementation("androidx.activity:activity-ktx:1.9.3")
    implementation("androidx.core:core-ktx:1.13.1")
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.robolectric:robolectric:4.16.1")
}
