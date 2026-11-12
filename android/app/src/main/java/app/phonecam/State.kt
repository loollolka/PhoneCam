package app.phonecam

import android.content.Context
import android.os.Handler
import android.os.Looper

enum class Status { STOPPED, SEARCHING, CONNECTING, LIVE }

data class CameraOption(val id: String, val label: String)

/** Общее состояние передачи: сервис пишет, экран читает. */
object StreamState {
    @Volatile var status = Status.STOPPED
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

    /** Разовое сообщение для пользователя; экран показывает его и стирает. */
    @Volatile var message: String? = null

    private val main = Handler(Looper.getMainLooper())
    private val listeners = LinkedHashSet<() -> Unit>()

    fun addListener(l: () -> Unit) { listeners.add(l) }
    fun removeListener(l: () -> Unit) { listeners.remove(l) }

    /** Сообщает экрану об изменениях; можно звать из любого потока. */
    fun changed() {
        main.post { listeners.toList().forEach { it() } }
    }
}

class Prefs(context: Context) {
    private val sp = context.getSharedPreferences("phonecam", Context.MODE_PRIVATE)

    var cameraId: String
        get() = sp.getString("camera", "") ?: ""
        set(v) = sp.edit().putString("camera", v).apply()

    /** Высота кадра: 720 или 1080. */
    var resolution: Int
        get() = sp.getInt("resolution", 720)
        set(v) = sp.edit().putInt("resolution", v).apply()

    /** Качество JPEG, 1–100. */
    var quality: Int
        get() = sp.getInt("quality", 80)
        set(v) = sp.edit().putInt("quality", v).apply()

    var autoDim: Boolean
        get() = sp.getBoolean("autoDim", true)
        set(v) = sp.edit().putBoolean("autoDim", v).apply()

    /** Адрес компьютера, заданный вручную; пусто — искать автоматически. */
    var host: String
        get() = sp.getString("host", "") ?: ""
        set(v) = sp.edit().putString("host", v).apply()
}
