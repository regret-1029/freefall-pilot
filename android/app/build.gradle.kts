plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
}

android {
    namespace = "com.freefall.pilot"
    compileSdk = 36

    defaultConfig {
        applicationId = "com.freefall.pilot"
        minSdk = 26
        targetSdk = 36
        versionCode = 19
        versionName = "0.4.13"
        buildConfigField("String", "UPDATE_REPO", "\"regret-1029/freefall-pilot\"")
    }

    // Shared, stable signing key so cloud (GitHub Actions) builds can upgrade locally-built installs.
    // CI restores it from the FFP_KEYSTORE_B64 secret; local builds fall back to the default debug keystore.
    val ffpKeystorePath = System.getenv("FFP_KEYSTORE_FILE")?.takeIf { it.isNotBlank() && file(it).exists() }
    signingConfigs {
        if (ffpKeystorePath != null) {
            create("ffpShared") {
                storeFile = file(ffpKeystorePath)
                storePassword = System.getenv("FFP_KEYSTORE_PASSWORD") ?: "android"
                keyAlias = System.getenv("FFP_KEY_ALIAS") ?: "androiddebugkey"
                keyPassword = System.getenv("FFP_KEY_PASSWORD") ?: "android"
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
        }
        debug {
            isMinifyEnabled = false
            if (ffpKeystorePath != null) {
                signingConfig = signingConfigs.getByName("ffpShared")
            }
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }

    buildFeatures {
        compose = true
        buildConfig = true
    }

    testOptions {
        unitTests.isReturnDefaultValues = true
    }

    packaging {
        resources {
            excludes += "/META-INF/{AL2.0,LGPL2.1}"
        }
    }
}

dependencies {
    val composeBom = platform("androidx.compose:compose-bom:2024.12.01")
    implementation(composeBom)

    implementation("androidx.core:core-ktx:1.15.0")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.8.7")
    implementation("androidx.lifecycle:lifecycle-viewmodel-compose:2.8.7")
    implementation("androidx.activity:activity-compose:1.9.3")
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.ui:ui-graphics")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.material:material-icons-extended")

    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.9.0")
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    implementation("com.squareup.okhttp3:okhttp-sse:4.12.0")

    // Offline QR scanner (zero Google Play Services dependency — ideal for OnePlus/ColorOS)
    implementation("com.journeyapps:zxing-android-embedded:4.3.0")
    implementation("com.google.zxing:core:3.5.3")

    // JVM unit tests (fast, zero-emulator MockWebServer verification)
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.jetbrains.kotlinx:kotlinx-coroutines-test:1.9.0")
    testImplementation("com.squareup.okhttp3:mockwebserver:4.12.0")
    testImplementation("org.json:json:20240303")
}
