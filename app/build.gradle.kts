plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

val releaseSigningVariables = listOf(
    "RELEASE_STORE_FILE",
    "RELEASE_STORE_PASSWORD",
    "RELEASE_KEY_ALIAS",
    "RELEASE_KEY_PASSWORD",
)

android {
    namespace = "cz.blackhex.castreceiver"
    compileSdk = 35

    signingConfigs {
        create("release") {
            storeFile = rootProject.file(
                System.getenv("RELEASE_STORE_FILE") ?: "release-signing-not-configured.keystore"
            )
            storePassword = System.getenv("RELEASE_STORE_PASSWORD") ?: "not-configured"
            keyAlias = System.getenv("RELEASE_KEY_ALIAS") ?: "not-configured"
            keyPassword = System.getenv("RELEASE_KEY_PASSWORD") ?: "not-configured"
        }
    }

    defaultConfig {
        applicationId = "cz.blackhex.castreceiver"
        minSdk = 26
        targetSdk = 35
        versionCode = 1
        versionName = "1.0"
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            signingConfig = signingConfigs.getByName("release")
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }
}

dependencies {
    // AndroidX
    implementation("androidx.core:core-ktx:1.15.0")
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation("androidx.leanback:leanback:1.0.0")
    implementation("androidx.constraintlayout:constraintlayout:2.2.0")

    // Media3 (ExoPlayer) for video playback
    implementation("androidx.media3:media3-exoplayer:1.5.1")
    implementation("androidx.media3:media3-exoplayer-hls:1.5.1")
    implementation("androidx.media3:media3-exoplayer-dash:1.5.1")
    implementation("androidx.media3:media3-ui:1.5.1")
    implementation("androidx.media3:media3-session:1.5.1")

    // Google Cast - Cast Connect (Android TV receiver)
    implementation("com.google.android.gms:play-services-cast-tv:21.1.1")

    // Material Design
    implementation("com.google.android.material:material:1.12.0")

    testImplementation("junit:junit:4.13.2")
}

val validateReleaseSigning = tasks.register("validateReleaseSigning") {
    group = "verification"
    description = "Validates the environment-based release signing configuration."

    doLast {
        val missingVariables = releaseSigningVariables.filter {
            System.getenv(it).isNullOrBlank()
        }
        if (missingVariables.isNotEmpty()) {
            throw GradleException(
                "Release signing is not configured. Set: ${missingVariables.joinToString(", ")}"
            )
        }

        val storeFile = rootProject.file(checkNotNull(System.getenv("RELEASE_STORE_FILE")))
        if (!storeFile.isFile) {
            throw GradleException("Release keystore not found: $storeFile")
        }
    }
}

tasks.matching { it.name in setOf("packageRelease", "signReleaseBundle") }.configureEach {
    dependsOn(validateReleaseSigning)
}
