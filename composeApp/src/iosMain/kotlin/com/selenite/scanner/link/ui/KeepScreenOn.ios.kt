package com.selenite.scanner.link.ui

import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import platform.Foundation.NSNotificationCenter
import platform.Foundation.NSOperationQueue
import platform.Foundation.NSThread
import platform.UIKit.UIApplication
import platform.UIKit.UIApplicationDidBecomeActiveNotification
import platform.UIKit.UIApplicationDidEnterBackgroundNotification
import platform.UIKit.UIApplicationState
import platform.UIKit.UIApplicationWillResignActiveNotification

private fun onMain(action: () -> Unit) {
    if (NSThread.isMainThread) action()
    else NSOperationQueue.mainQueue.addOperationWithBlock(action)
}

// The scanner also holds this setting during Batch Auto-Scan. Overlapping
// compositions must not clear one another's request or change an idle app.
private object ScreenAwake {
    private var owners = 0
    private var wasDisabled = false

    fun acquire() {
        val app = UIApplication.sharedApplication
        if (owners++ == 0) {
            wasDisabled = app.idleTimerDisabled
            app.idleTimerDisabled = true
        }
    }

    fun release() {
        if (--owners == 0) UIApplication.sharedApplication.idleTimerDisabled = wasDisabled
    }
}

@Composable
actual fun KeepScreenOn(enabled: Boolean) {
    // CollectionScreen passes isActive, which remains false throughout pre-warming.
    if (!enabled) return
    DisposableEffect(Unit) {
        var held = false
        var disposed = false
        val center = NSNotificationCenter.defaultCenter
        val observers = mutableListOf<Any>()
        fun acquire() {
            if (!disposed && !held &&
                UIApplication.sharedApplication.applicationState == UIApplicationState.UIApplicationStateActive
            ) {
                ScreenAwake.acquire()
                held = true
            }
        }
        fun release() {
            if (held) {
                held = false
                ScreenAwake.release()
            }
        }
        onMain {
            if (disposed) return@onMain
            acquire()
            // Batch Auto-Scan can stay mounted while interrupted. Terminated Link
            // sessions dispose their effect when the coordinator clears isActive.
            observers += center.addObserverForName(
                UIApplicationDidBecomeActiveNotification, null, NSOperationQueue.mainQueue,
            ) { acquire() }
            // Recomposition can be suspended in the background. Release immediately
            // even if the coordinator's terminal state has not yet reached Compose.
            for (name in listOf(UIApplicationWillResignActiveNotification, UIApplicationDidEnterBackgroundNotification)) {
                observers += center.addObserverForName(name, null, NSOperationQueue.mainQueue) { release() }
            }
        }
        onDispose {
            onMain {
                disposed = true
                observers.forEach { center.removeObserver(it) }
                release()
            }
        }
    }
}
