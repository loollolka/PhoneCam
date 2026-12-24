package app.phonecam

import android.content.Context
import android.os.Handler
import android.os.Looper

enum class Status { STOPPED, SEARCHING, CONNECTING, LIVE }

/** Why there is no picture although the stream is on. */
enum class Problem { NONE, BUSY, DISABLED, MISSING, FAILED }

/**
 * What kind of camera it is. The computer gets [key] and names the camera in its own language.
 * Version 1.0 for the computer knows only [oldName] and shows it as it is.
 */
enum class CameraKind(val key: String, val oldName: String) {
    MAIN("main", "Основная"),
    WIDE("wide", "Широкая"),
    TELE("tele", "Теле"),
    BACK("back", "Задняя"),
    FRONT("front", "Фронт"),
}

/** One camera of the phone; [number] is above 1 when there are several of the same kind. */
data class CameraOption(val id: String, val kind: CameraKind, val number: Int) {
    val oldLabel: String get() = if (number > 1) "${kind.oldName} $number" else kind.oldName

    fun label(context: Context): String {
        val name = context.getString(
            when (kind) {
                CameraKind.MAIN -> R.string.camera_main
                CameraKind.WIDE -> R.string.camera_wide
                CameraKind.TELE -> R.string.camera_tele
                CameraKind.BACK -> R.string.camera_back
                CameraKind.FRONT -> R.string.camera_front
            }
        )
        return if (number > 1) "$name $number" else name
    }
}

/** State of the stream: the service writes it, the screen reads it. */
object StreamState {
    @Volatile var status = Status.STOPPED
    @Volatile var problem = Problem.NONE
    @Volatile var pcName = ""
    @Volatile var fps = 0
    @Volatile var width = 0
    @Volatile var height = 0
    @Volatile var cameras: List<CameraOption> = emptyList()
    @Volatile var activeCamera = ""
    @Volatile var zoom = 1f
    @Volatile var zoomMin = 1f
    @Volatile var zoomMax = 1f
    @Volatile var torch = false
    @Volatile var hasFlash = false

    /** A text to show once, as a resource id; the screen shows it and clears it. */
    @Volatile var message: Int? = null

    /** The stream has already been started by itself since the app came up. */
    var autoStarted = false

    private val main = Handler(Looper.getMainLooper())
    private val listeners = LinkedHashSet<() -> Unit>()

    fun addListener(l: () -> Unit) { listeners.add(l) }
    fun removeListener(l: () -> Unit) { listeners.remove(l) }

    /** Tells the screen that something has changed; can be called from any thread. */
    fun changed() {
        main.post { listeners.toList().forEach { it() } }
    }
}

class Prefs(context: Context) {
    private val sp = context.getSharedPreferences("phonecam", Context.MODE_PRIVATE)

    /**
     * Language of the app, "en" or "ru". Settings without a language were saved by version 1.0,
     * which had only Russian, so for them it stays Russian.
     */
    var lang: String
        get() = sp.getString("lang", null)
            ?: (if (sp.all.isEmpty()) Lang.EN else Lang.RU).also { lang = it }
        set(v) = sp.edit().putString("lang", v).apply()

    var cameraId: String
        get() = sp.getString("camera", "") ?: ""
        set(v) = sp.edit().putString("camera", v).apply()

    /** Height of the picture: 720 or 1080. */
    var resolution: Int
        get() = sp.getInt("resolution", 720)
        set(v) = sp.edit().putInt("resolution", v).apply()

    /** JPEG quality, 1 to 100. */
    var quality: Int
        get() = sp.getInt("quality", 80)
        set(v) = sp.edit().putInt("quality", v).apply()

    var autoDim: Boolean
        get() = sp.getBoolean("autoDim", true)
        set(v) = sp.edit().putBoolean("autoDim", v).apply()

    /** Address of the computer entered by hand; empty means look for it. */
    var host: String
        get() = sp.getString("host", "") ?: ""
        set(v) = sp.edit().putString("host", v).apply()
}
