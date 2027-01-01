package com.kartikstudio.app

import android.app.Application
import androidx.media3.common.util.UnstableApi

/** Holds the singleton controller so a running export survives activity recreation. */
@UnstableApi
class KartikStudioApp : Application() {

    val controller: StudioController by lazy { StudioController(this) }

    override fun onCreate() {
        super.onCreate()
    }
}
