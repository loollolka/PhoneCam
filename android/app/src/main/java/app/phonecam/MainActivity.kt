package app.phonecam

import android.Manifest
import android.annotation.SuppressLint
import android.app.AlertDialog
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.provider.Settings
import android.text.InputType
import android.view.MotionEvent
import android.view.Surface
import android.view.SurfaceHolder
import android.view.SurfaceView
import android.view.View
import android.view.WindowManager
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.content.ContextCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import java.util.Locale

class MainActivity : ComponentActivity() {

    private lateinit var prefs: Prefs
    private lateinit var tally: TallyView
    private lateinit var status: TextView
    private lateinit var readout: TextView
    private lateinit var preview: SurfaceView
    private lateinit var marks: MarksView
    private lateinit var emptyHint: TextView
    private lateinit var cameraSeg: LinearLayout
    private lateinit var zoomValue: TextView
    private lateinit var zoomOut: View
    private lateinit var zoomIn: View
    private lateinit var torchButton: View
    private lateinit var computerValue: TextView
    private lateinit var stopButton: TextView
    private lateinit var dimOverlay: FrameLayout
    private lateinit var dimHint: TextView

    private val handler = Handler(Looper.getMainLooper())
    private var dimmed = false
    private var lastTap = 0L
    private var shownCameras: List<CameraOption> = emptyList()
    private var shownActive = ""
    private var shownResolution = 0
    private var shownQuality = 0
    private var askedOnce = false
    private var surface: Surface? = null
    private var surfaceGiven = false

    private val stateListener: () -> Unit = { render() }
    private val autoDim = Runnable {
        if (prefs.autoDim && !dimmed && StreamState.status == Status.LIVE) setDim(true)
    }
    private val hideDimHint = Runnable { dimHint.animate().alpha(0f).setDuration(300).start() }

    private val permissions = registerForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) { startIfAllowed() }

    @SuppressLint("ClickableViewAccessibility")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        prefs = Prefs(this)
        setContentView(R.layout.main)

        tally = findViewById(R.id.tally)
        status = findViewById(R.id.status)
        readout = findViewById(R.id.readout)
        preview = findViewById(R.id.preview)
        marks = findViewById(R.id.marks)
        emptyHint = findViewById(R.id.emptyHint)
        cameraSeg = findViewById(R.id.cameraSeg)
        zoomValue = findViewById(R.id.zoomValue)
        zoomOut = findViewById(R.id.zoomOut)
        zoomIn = findViewById(R.id.zoomIn)
        torchButton = findViewById(R.id.torchButton)
        computerValue = findViewById(R.id.computerValue)
        stopButton = findViewById(R.id.stopButton)
        dimOverlay = findViewById(R.id.dimOverlay)
        dimHint = findViewById(R.id.dimHint)

        findViewById<View>(R.id.previewBox).clipToOutline = true

        // Картинка на экране всегда 1280×720: это не влияет на разрешение передачи
        preview.holder.setFixedSize(1280, 720)
        preview.holder.addCallback(object : SurfaceHolder.Callback {
            override fun surfaceCreated(holder: SurfaceHolder) = Unit
            override fun surfaceChanged(holder: SurfaceHolder, format: Int, width: Int, height: Int) {
                surface = holder.surface
                surfaceGiven = false
                giveSurface()
            }
            override fun surfaceDestroyed(holder: SurfaceHolder) {
                surface = null
                surfaceGiven = false
                StreamService.instance?.setPreviewSurface(null)
            }
        })
        // Касание по картинке наводит фокус в эту точку
        marks.setOnTouchListener { view, event ->
            if (event.actionMasked == MotionEvent.ACTION_UP && StreamState.status != Status.STOPPED) {
                marks.showFocus(event.x, event.y)
                StreamService.instance?.focusAt(event.x / view.width, event.y / view.height, true)
            }
            true
        }

        zoomOut.setOnClickListener { StreamService.instance?.zoomStep(-1) }
        zoomIn.setOnClickListener { StreamService.instance?.zoomStep(1) }
        findViewById<View>(R.id.focusButton).setOnClickListener {
            marks.showFocus(marks.width / 2f, marks.height / 2f)
            StreamService.instance?.focusAt(0.5f, 0.5f, true)
        }
        torchButton.setOnClickListener { StreamService.instance?.setTorch(!StreamState.torch) }

        findViewById<ToggleView>(R.id.autoDim).apply {
            checked = prefs.autoDim
            onChange = {
                prefs.autoDim = it
                scheduleDim()
            }
        }

        findViewById<View>(R.id.computerRow).setOnClickListener { askComputer() }
        findViewById<View>(R.id.dimButton).setOnClickListener { setDim(true) }
        stopButton.setOnClickListener {
            if (StreamState.status == Status.STOPPED) startIfAllowed(request = true)
            else StreamService.stop(this)
        }
        dimOverlay.setOnClickListener {
            val now = SystemClock.elapsedRealtime()
            if (now - lastTap < 400) setDim(false) else showDimHint()
            lastTap = now
        }

        startIfAllowed(request = true)
    }

    override fun onStart() {
        super.onStart()
        StreamState.addListener(stateListener)
        render()
        scheduleDim()
    }

    override fun onStop() {
        StreamState.removeListener(stateListener)
        handler.removeCallbacks(autoDim)
        super.onStop()
    }

    override fun dispatchTouchEvent(event: MotionEvent): Boolean {
        if (event.actionMasked == MotionEvent.ACTION_DOWN) scheduleDim()
        return super.dispatchTouchEvent(event)
    }

    // --- запуск и разрешения -----------------------------------------------

    private fun hasCamera() =
        ContextCompat.checkSelfPermission(this, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED

    private fun startIfAllowed(request: Boolean = false) {
        if (hasCamera()) {
            StreamService.start(this)
        } else if (request && !askedOnce) {
            askedOnce = true
            val wanted = ArrayList<String>().apply {
                add(Manifest.permission.CAMERA)
                if (Build.VERSION.SDK_INT >= 33) add(Manifest.permission.POST_NOTIFICATIONS)
            }
            permissions.launch(wanted.toTypedArray())
        } else if (request) {
            // Система больше не показывает запрос — открываем настройки приложения
            startActivity(
                Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.fromParts("package", packageName, null))
            )
        }
        render()
    }

    /** Отдаёт сервису поверхность предпросмотра один раз, как только есть и она, и сервис. */
    private fun giveSurface() {
        val s = surface ?: return
        val service = StreamService.instance ?: return
        if (surfaceGiven) return
        surfaceGiven = true
        service.setPreviewSurface(s)
    }

    // --- отображение состояния ---------------------------------------------

    private fun render() {
        val state = StreamState.status
        val live = state == Status.LIVE
        val stopped = state == Status.STOPPED
        tally.live = live
        status.text = when (state) {
            Status.STOPPED -> if (hasCamera()) "Остановлено" else "Нет доступа к камере"
            Status.SEARCHING -> "Поиск компьютера"
            Status.CONNECTING -> "Подключение · ${StreamState.pcName}"
            Status.LIVE -> "В эфире · ${StreamState.pcName}"
        }
        readout.text = if (live && StreamState.fps > 0)
            "${StreamState.width}×${StreamState.height}  ${StreamState.fps} к/с" else ""
        stopButton.text = if (stopped) "Начать" else "Остановить"
        emptyHint.visibility = if (stopped) View.VISIBLE else View.GONE
        emptyHint.text = if (hasCamera()) "Передача остановлена" else "Разрешите доступ к камере"
        computerValue.text = prefs.host.ifBlank { "Автопоиск" }

        val zoom = StreamState.zoom
        zoomValue.text = String.format(Locale.ROOT, "%.1f×", zoom).replace('.', ',')
        zoomOut.alpha = if (!stopped && zoom > StreamState.zoomMin + 0.01f) 1f else 0.35f
        zoomIn.alpha = if (!stopped && zoom < StreamState.zoomMax - 0.01f) 1f else 0.35f
        torchButton.isSelected = StreamState.torch
        torchButton.alpha = if (!stopped && StreamState.hasFlash) 1f else 0.35f

        if (stopped) {
            surfaceGiven = false
            window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        } else {
            window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
            giveSurface()
        }

        val cameras = StreamState.cameras
        val active = StreamState.activeCamera
        if (cameras != shownCameras || active != shownActive) {
            shownCameras = cameras
            shownActive = active
            buildSegmented(cameraSeg, cameras.map { it.label to it.id }, active) {
                prefs.cameraId = it
                StreamService.instance?.reopen()
            }
        }

        // Разрешение и качество могли поменять с компьютера — показываем актуальные
        if (prefs.resolution != shownResolution) {
            shownResolution = prefs.resolution
            buildSegmented(
                findViewById(R.id.resolutionSeg),
                listOf("720p" to 720, "1080p" to 1080), shownResolution
            ) {
                shownResolution = it
                prefs.resolution = it
                StreamService.instance?.reopen()
            }
        }
        if (prefs.quality != shownQuality) {
            shownQuality = prefs.quality
            buildSegmented(
                findViewById(R.id.qualitySeg),
                listOf("Эконом" to 60, "Обычное" to 80, "Высокое" to 92), shownQuality
            ) {
                shownQuality = it
                prefs.quality = it
                StreamService.instance?.reloadQuality()
            }
        }

        StreamState.message?.let {
            StreamState.message = null
            Toast.makeText(this, it, Toast.LENGTH_LONG).show()
        }
        if (stopped && dimmed) setDim(false)
    }

    // --- гашение экрана -----------------------------------------------------

    private fun scheduleDim() {
        handler.removeCallbacks(autoDim)
        if (prefs.autoDim && !dimmed) handler.postDelayed(autoDim, 15_000)
    }

    private fun showDimHint() {
        handler.removeCallbacks(hideDimHint)
        dimHint.animate().cancel()
        dimHint.alpha = 1f
        handler.postDelayed(hideDimHint, 2000)
    }

    /** Чёрный экран с минимальной яркостью: на OLED пиксели выключены, передача идёт. */
    private fun setDim(on: Boolean) {
        dimmed = on
        dimOverlay.visibility = if (on) View.VISIBLE else View.GONE
        val attrs = window.attributes
        attrs.screenBrightness = if (on) 0.01f else WindowManager.LayoutParams.BRIGHTNESS_OVERRIDE_NONE
        window.attributes = attrs
        val bars = WindowCompat.getInsetsController(window, window.decorView)
        if (on) {
            bars.systemBarsBehavior = WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
            bars.hide(WindowInsetsCompat.Type.systemBars())
            showDimHint()
        } else {
            bars.show(WindowInsetsCompat.Type.systemBars())
            scheduleDim()
        }
    }

    // --- адрес компьютера ---------------------------------------------------

    private fun askComputer() {
        val input = EditText(this).apply {
            setText(prefs.host)
            hint = "192.168.1.10"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
            setSingleLine()
        }
        val pad = (20 * resources.displayMetrics.density).toInt()
        val box = FrameLayout(this).apply {
            setPadding(pad, pad / 2, pad, 0)
            addView(input)
        }
        AlertDialog.Builder(this)
            .setTitle("Адрес компьютера")
            .setMessage("Оставьте пустым, чтобы телефон искал компьютер сам. Адрес показан в PhoneCam на ПК")
            .setView(box)
            .setPositiveButton("Сохранить") { _, _ ->
                prefs.host = input.text.toString().trim()
                StreamService.instance?.reconnect()
                render()
            }
            .setNegativeButton("Отмена", null)
            .show()
    }
}
