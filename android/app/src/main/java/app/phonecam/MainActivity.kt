package app.phonecam

import android.Manifest
import android.annotation.SuppressLint
import android.app.AlertDialog
import android.content.Context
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

class MainActivity : ComponentActivity() {

    private lateinit var prefs: Prefs
    private lateinit var tally: TallyView
    private lateinit var status: TextView
    private lateinit var readout: TextView
    private lateinit var preview: SurfaceView
    private lateinit var marks: MarksView
    private lateinit var hint: TextView
    private lateinit var cameraSeg: LinearLayout
    private lateinit var zoomValue: TextView
    private lateinit var zoomOut: View
    private lateinit var zoomIn: View
    private lateinit var focusButton: View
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
    private var waitingForAccess = false
    private var searchingSince = 0L
    private var surface: Surface? = null
    private var surfaceGiven = false

    private val stateListener: () -> Unit = { render() }
    private val autoDim = Runnable {
        if (prefs.autoDim && !dimmed && StreamState.status == Status.LIVE) setDim(true)
    }
    private val hideDimHint = Runnable { dimHint.animate().alpha(0f).setDuration(300).start() }
    private val showSearchHint = Runnable { render() }

    private val permissions = registerForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) { startIfAllowed() }

    override fun attachBaseContext(base: Context) = super.attachBaseContext(Lang.wrap(base))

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
        hint = findViewById(R.id.hint)
        cameraSeg = findViewById(R.id.cameraSeg)
        zoomValue = findViewById(R.id.zoomValue)
        zoomOut = findViewById(R.id.zoomOut)
        zoomIn = findViewById(R.id.zoomIn)
        focusButton = findViewById(R.id.focusButton)
        torchButton = findViewById(R.id.torchButton)
        computerValue = findViewById(R.id.computerValue)
        stopButton = findViewById(R.id.stopButton)
        dimOverlay = findViewById(R.id.dimOverlay)
        dimHint = findViewById(R.id.dimHint)

        findViewById<View>(R.id.previewBox).clipToOutline = true

        // The picture on the screen is always 1280x720; this does not change the resolution of the stream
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
        // A tap on the picture focuses on that point
        marks.setOnTouchListener { view, event ->
            if (event.actionMasked == MotionEvent.ACTION_UP && StreamState.status != Status.STOPPED) {
                marks.showFocus(event.x, event.y)
                StreamService.instance?.focusAt(event.x / view.width, event.y / view.height, true)
            }
            true
        }

        zoomOut.setOnClickListener { StreamService.instance?.zoomStep(-1) }
        zoomIn.setOnClickListener { StreamService.instance?.zoomStep(1) }
        focusButton.setOnClickListener {
            if (StreamState.status == Status.STOPPED) return@setOnClickListener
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

        buildSegmented(findViewById(R.id.langSeg), listOf("English" to Lang.EN, "Русский" to Lang.RU), prefs.lang) {
            prefs.lang = it
            StreamService.instance?.languageChanged()
            recreate()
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

        // The stream starts by itself, but not again when only the language was switched
        if (savedInstanceState == null || !StreamState.autoStarted) {
            StreamState.autoStarted = true
            startIfAllowed(request = true)
        }
    }

    override fun onStart() {
        super.onStart()
        StreamState.addListener(stateListener)
        // Back from the settings of the phone with the permission: go on without another tap
        if (waitingForAccess && hasCamera()) startIfAllowed()
        waitingForAccess = false
        render()
        scheduleDim()
    }

    override fun onStop() {
        StreamState.removeListener(stateListener)
        handler.removeCallbacks(autoDim)
        handler.removeCallbacks(showSearchHint)
        searchingSince = 0L
        super.onStop()
    }

    override fun dispatchTouchEvent(event: MotionEvent): Boolean {
        if (event.actionMasked == MotionEvent.ACTION_DOWN) scheduleDim()
        return super.dispatchTouchEvent(event)
    }

    // --- start and permissions ----------------------------------------------

    private fun hasCamera() =
        ContextCompat.checkSelfPermission(this, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED

    private fun startIfAllowed(request: Boolean = false) {
        if (hasCamera()) {
            StreamService.start(this)
        } else if (request && (!askedOnce || shouldShowRequestPermissionRationale(Manifest.permission.CAMERA))) {
            askedOnce = true
            val wanted = ArrayList<String>().apply {
                add(Manifest.permission.CAMERA)
                if (Build.VERSION.SDK_INT >= 33) add(Manifest.permission.POST_NOTIFICATIONS)
            }
            permissions.launch(wanted.toTypedArray())
        } else if (request) {
            // The system does not ask any more: open the settings of the app
            waitingForAccess = true
            startActivity(
                Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.fromParts("package", packageName, null))
            )
        }
        render()
    }

    /** Gives the service the place for the picture once, as soon as both exist. */
    private fun giveSurface() {
        val s = surface ?: return
        val service = StreamService.instance ?: return
        if (surfaceGiven) return
        surfaceGiven = true
        service.setPreviewSurface(s)
    }

    // --- showing the state --------------------------------------------------

    private fun render() {
        val state = StreamState.status
        val live = state == Status.LIVE && StreamState.problem == Problem.NONE
        val stopped = state == Status.STOPPED
        tally.live = live
        status.text = when (state) {
            Status.STOPPED -> getString(if (hasCamera()) R.string.status_stopped else R.string.status_no_access)
            Status.SEARCHING -> getString(R.string.status_searching)
            Status.CONNECTING -> getString(R.string.status_connecting, StreamState.pcName)
            Status.LIVE -> getString(if (live) R.string.status_live else R.string.status_connected, StreamState.pcName)
        }
        readout.text = if (live && StreamState.fps > 0)
            getString(R.string.readout, StreamState.width, StreamState.height, StreamState.fps) else ""
        stopButton.setText(if (stopped) R.string.start else R.string.stop)
        val hintText = hintText(state)
        hint.visibility = if (hintText != 0) View.VISIBLE else View.GONE
        if (hintText != 0) hint.setText(hintText)
        computerValue.text = prefs.host.ifBlank { getString(R.string.computer_auto) }

        val zoom = StreamState.zoom
        zoomValue.text = getString(R.string.zoom_value, zoom)
        zoomOut.alpha = if (!stopped && zoom > StreamState.zoomMin + 0.01f) 1f else 0.35f
        zoomIn.alpha = if (!stopped && zoom < StreamState.zoomMax - 0.01f) 1f else 0.35f
        focusButton.alpha = if (!stopped) 1f else 0.35f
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
            buildSegmented(cameraSeg, cameras.map { it.label(this) to it.id }, active) {
                prefs.cameraId = it
                StreamService.instance?.reopen()
            }
        }

        // The computer may have changed the resolution or the quality: show what is set now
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
                listOf(
                    getString(R.string.quality_low) to 60,
                    getString(R.string.quality_normal) to 80,
                    getString(R.string.quality_high) to 92
                ), shownQuality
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

    /** What to write over the picture, 0 for nothing. */
    private fun hintText(state: Status): Int {
        if (state == Status.STOPPED || state == Status.LIVE) {
            searchingSince = 0L
            handler.removeCallbacks(showSearchHint)
        } else if (searchingSince == 0L) {
            // Usually the computer is found at once, so the advice waits a little
            searchingSince = SystemClock.elapsedRealtime()
            handler.postDelayed(showSearchHint, SEARCH_HINT_MS)
        }
        return when {
            state == Status.STOPPED -> if (hasCamera()) R.string.hint_stopped else R.string.hint_no_access
            StreamState.problem == Problem.BUSY -> R.string.hint_busy
            StreamState.problem == Problem.DISABLED -> R.string.hint_disabled
            StreamState.problem == Problem.MISSING -> R.string.hint_missing
            StreamState.problem == Problem.FAILED -> R.string.hint_failed
            searchingSince != 0L && SystemClock.elapsedRealtime() - searchingSince >= SEARCH_HINT_MS ->
                R.string.hint_searching
            else -> 0
        }
    }

    // --- turning the screen off ---------------------------------------------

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

    /** A black screen with the lowest brightness: OLED pixels are off, the stream goes on. */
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

    // --- address of the computer --------------------------------------------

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
            .setTitle(R.string.address_title)
            .setMessage(R.string.address_text)
            .setView(box)
            .setPositiveButton(R.string.save) { _, _ ->
                prefs.host = input.text.toString().trim()
                StreamService.instance?.reconnect()
                render()
            }
            .setNegativeButton(R.string.cancel, null)
            .show()
    }

    private companion object {
        const val SEARCH_HINT_MS = 5000L
    }
}
