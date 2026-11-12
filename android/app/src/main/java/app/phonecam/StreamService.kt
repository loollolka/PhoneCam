package app.phonecam

import android.annotation.SuppressLint
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.graphics.ImageFormat
import android.graphics.Rect
import android.graphics.YuvImage
import android.hardware.camera2.CameraCaptureSession
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraDevice
import android.hardware.camera2.CameraManager
import android.hardware.camera2.CameraMetadata
import android.hardware.camera2.CaptureRequest
import android.hardware.camera2.params.MeteringRectangle
import android.media.Image
import android.media.ImageReader
import android.net.wifi.WifiManager
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.os.IBinder
import android.os.PowerManager
import android.os.SystemClock
import android.provider.Settings
import android.util.Range
import android.util.Size
import android.view.OrientationEventListener
import android.view.Surface
import androidx.core.content.ContextCompat
import java.io.BufferedReader
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.io.InputStreamReader
import java.io.OutputStream
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.NetworkInterface
import java.net.Socket
import kotlin.concurrent.thread
import kotlin.math.abs
import org.json.JSONArray
import org.json.JSONObject

/**
 * Держит камеру и соединение с компьютером. Работает как foreground-сервис,
 * поэтому передача продолжается при погашенном и заблокированном экране.
 *
 * Камера открывается напрямую через Camera2: так доступны и те модули
 * (широкоугольный, телевик), которые телефон не показывает в общем списке.
 */
class StreamService : Service() {

    private lateinit var prefs: Prefs
    private lateinit var manager: CameraManager
    private val camThread = HandlerThread("phonecam-camera").apply { start() }
    private val camHandler = Handler(camThread.looper)
    private val encThread = HandlerThread("phonecam-encode").apply { start() }
    private val encHandler = Handler(encThread.looper)

    // Состояние камеры: трогаем только из camHandler
    private var device: CameraDevice? = null
    private var session: CameraCaptureSession? = null
    private var reader: ImageReader? = null
    private var previewSurface: Surface? = null
    private var chars: CameraCharacteristics? = null
    private var openId = ""
    private var mainId = ""
    private val blocked = HashSet<String>()
    private var gotFrame = false
    private var zoom = 1f
    private var zoomRange = Range(1f, 1f)
    private var torch = false
    private var hasFlash = false
    private var focusArea: MeteringRectangle? = null

    @Volatile private var sensorOrientation = 90
    @Volatile private var frontFacing = false
    @Volatile private var deviceDegrees = 0
    private var orientation: OrientationEventListener? = null
    private var wifiLock: WifiManager.WifiLock? = null
    private var wakeLock: PowerManager.WakeLock? = null

    @Volatile private var running = false
    @Volatile private var socket: Socket? = null
    @Volatile private var output: OutputStream? = null
    @Volatile private var writeStarted = 0L
    @Volatile private var quality = 80
    private val socketLock = Any()

    private var nv21 = ByteArray(0)
    private var rowV = ByteArray(0)
    private var rowU = ByteArray(0)
    private val jpeg = ByteArrayOutputStream(512 * 1024)
    private val header = ByteArray(5)
    private var frames = 0
    private var statsTime = 0L

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        instance = this
        prefs = Prefs(this)
        quality = prefs.quality
        manager = getSystemService(Context.CAMERA_SERVICE) as CameraManager
        startInForeground()
        acquireLocks()

        running = true
        StreamState.status = Status.SEARCHING
        StreamState.changed()
        thread(name = "phonecam-net") { networkLoop() }

        orientation = object : OrientationEventListener(this) {
            override fun onOrientationChanged(degrees: Int) {
                if (degrees != ORIENTATION_UNKNOWN) deviceDegrees = (degrees + 45) / 90 * 90 % 360
            }
        }.also { it.enable() }

        camHandler.post {
            listCameras()
            openCamera()
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) stopSelf()
        return START_NOT_STICKY
    }

    override fun onDestroy() {
        running = false
        instance = null
        orientation?.disable()
        closeConnection()
        camHandler.post {
            closeCamera()
            camThread.quitSafely()
            encThread.quitSafely()
        }
        wifiLock?.let { if (it.isHeld) it.release() }
        wakeLock?.let { if (it.isHeld) it.release() }
        StreamState.status = Status.STOPPED
        StreamState.fps = 0
        StreamState.torch = false
        StreamState.changed()
        super.onDestroy()
    }

    // --- уведомление и блокировки ------------------------------------------

    private fun startInForeground() {
        val notifications = getSystemService(NotificationManager::class.java)
        notifications.createNotificationChannel(
            NotificationChannel(CHANNEL, "Передача камеры", NotificationManager.IMPORTANCE_LOW)
        )
        val open = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE
        )
        val stop = PendingIntent.getService(
            this, 1, Intent(this, StreamService::class.java).setAction(ACTION_STOP),
            PendingIntent.FLAG_IMMUTABLE
        )
        val notification = Notification.Builder(this, CHANNEL)
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle("PhoneCam")
            .setContentText("Камера передаётся на компьютер")
            .setContentIntent(open)
            .setOngoing(true)
            .addAction(Notification.Action.Builder(null, "Остановить", stop).build())
            .build()
        if (Build.VERSION.SDK_INT >= 30) {
            startForeground(1, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_CAMERA)
        } else {
            startForeground(1, notification)
        }
    }

    private fun acquireLocks() {
        val wifi = applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager
        @Suppress("DEPRECATION")
        val mode = if (Build.VERSION.SDK_INT >= 29) WifiManager.WIFI_MODE_FULL_LOW_LATENCY
        else WifiManager.WIFI_MODE_FULL_HIGH_PERF
        wifiLock = wifi.createWifiLock(mode, "phonecam:wifi").apply { acquire() }
        val power = getSystemService(Context.POWER_SERVICE) as PowerManager
        wakeLock = power.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "phonecam:cpu").apply { acquire() }
    }

    // --- список камер -------------------------------------------------------

    private fun characteristics(id: String): CameraCharacteristics? = try {
        manager.getCameraCharacteristics(id)
    } catch (e: Exception) {
        null
    }

    /** Эквивалентное фокусное расстояние: по нему отличаем ширик от телевика. */
    private fun focal35(c: CameraCharacteristics): Float {
        val focal = c.get(CameraCharacteristics.LENS_INFO_AVAILABLE_FOCAL_LENGTHS)?.firstOrNull() ?: return 0f
        val sensor = c.get(CameraCharacteristics.SENSOR_INFO_PHYSICAL_SIZE) ?: return 0f
        return if (sensor.width > 0f) focal * 36f / sensor.width else 0f
    }

    private fun isLogical(c: CameraCharacteristics): Boolean =
        c.get(CameraCharacteristics.REQUEST_AVAILABLE_CAPABILITIES)
            ?.contains(CameraMetadata.REQUEST_AVAILABLE_CAPABILITIES_LOGICAL_MULTI_CAMERA) == true

    /** Собирает список камер, включая скрытые: телефон отдаёт их по номеру, но не перечисляет. */
    private fun listCameras() {
        val public = try {
            manager.cameraIdList.toList()
        } catch (e: Exception) {
            emptyList()
        }
        val ids = LinkedHashSet(public)
        for (n in 0..9) ids.add(n.toString())

        class Found(val id: String, val front: Boolean, val focal: Float, val listed: Boolean)

        val found = ArrayList<Found>()
        for (id in ids) {
            if (id in blocked) continue
            val c = characteristics(id) ?: continue
            val facing = c.get(CameraCharacteristics.LENS_FACING) ?: continue
            if (facing == CameraMetadata.LENS_FACING_EXTERNAL) continue
            // Скрытую «общую» камеру пропускаем: её модули и так есть в списке по отдельности
            if (id !in public && isLogical(c)) continue
            found.add(Found(id, facing == CameraMetadata.LENS_FACING_FRONT, focal35(c), id in public))
        }
        val backs = found.filter { !it.front }.sortedBy { it.focal }
        val fronts = found.filter { it.front }
        val main = backs.firstOrNull { it.listed } ?: backs.firstOrNull()
        mainId = main?.id ?: fronts.firstOrNull()?.id ?: ""

        val list = ArrayList<CameraOption>()
        var extra = 1
        for (b in backs) {
            val label = when {
                b === main -> "Основная"
                main != null && b.focal > 0f && b.focal < main.focal * 0.8f -> "Широкая"
                main != null && b.focal > main.focal * 1.2f -> "Теле"
                else -> "Задняя ${++extra}"
            }
            list.add(CameraOption(b.id, label))
        }
        fronts.forEachIndexed { i, f -> list.add(CameraOption(f.id, if (i == 0) "Фронт" else "Фронт ${i + 1}")) }
        StreamState.cameras = list
        StreamState.changed()
        pushState()
    }

    // --- открытие камеры ----------------------------------------------------

    /** Пересоздаёт камеру под текущие настройки (камера, разрешение). */
    fun reopen() {
        camHandler.post { openCamera() }
    }

    @SuppressLint("MissingPermission")
    private fun openCamera() {
        closeCamera()
        if (!running) return
        val options = StreamState.cameras
        if (options.isEmpty()) return
        val id = (options.firstOrNull { it.id == prefs.cameraId } ?: options.firstOrNull { it.id == mainId }
        ?: options.first()).id
        val c = characteristics(id) ?: return cameraFailed(id)
        val size = chooseSize(c, prefs.resolution)

        chars = c
        openId = id
        gotFrame = false
        focusArea = null
        // Фонарик не сбрасываем: при смене камеры он остаётся включённым
        hasFlash = c.get(CameraCharacteristics.FLASH_INFO_AVAILABLE) == true
        sensorOrientation = c.get(CameraCharacteristics.SENSOR_ORIENTATION) ?: 90
        frontFacing = c.get(CameraCharacteristics.LENS_FACING) == CameraMetadata.LENS_FACING_FRONT
        zoomRange = if (Build.VERSION.SDK_INT >= 30)
            c.get(CameraCharacteristics.CONTROL_ZOOM_RATIO_RANGE) ?: Range(1f, 1f) else Range(1f, 1f)
        zoom = 1f.coerceIn(zoomRange.lower, zoomRange.upper)

        reader = ImageReader.newInstance(size.width, size.height, ImageFormat.YUV_420_888, 2).apply {
            setOnImageAvailableListener({ r ->
                val image = try {
                    r.acquireLatestImage()
                } catch (e: IllegalStateException) {
                    null
                }
                if (image != null) {
                    try {
                        onFrame(image)
                    } finally {
                        image.close()
                    }
                }
            }, encHandler)
        }
        try {
            manager.openCamera(id, object : CameraDevice.StateCallback() {
                override fun onOpened(camera: CameraDevice) {
                    device = camera
                    createSession()
                }

                override fun onDisconnected(camera: CameraDevice) {
                    camera.close()
                    if (device === camera) device = null
                }

                override fun onError(camera: CameraDevice, error: Int) {
                    camera.close()
                    if (device === camera || device == null) {
                        device = null
                        cameraFailed(id)
                    }
                }
            }, camHandler)
        } catch (e: Exception) {
            cameraFailed(id)
            return
        }
        StreamState.activeCamera = id
        StreamState.hasFlash = hasFlash
        publishControls()
    }

    /** Камера не открылась: скрытую убираем из списка и возвращаемся на основную. */
    private fun cameraFailed(id: String) {
        closeCamera()
        if (!running) return
        if (gotFrame) {
            // Камера работала и отвалилась (например, её забрало другое приложение) — пробуем снова
            camHandler.postDelayed({ if (running && device == null) openCamera() }, 1500)
            return
        }
        if (id != mainId) {
            blocked.add(id)
            prefs.cameraId = ""
            StreamState.message = "Телефон не даёт открыть эту камеру"
            listCameras()
            openCamera()
        } else {
            camHandler.postDelayed({ if (running && device == null) openCamera() }, 2000)
        }
    }

    private fun closeCamera() {
        try {
            session?.close()
        } catch (e: Exception) {
            // уже закрыта
        }
        session = null
        try {
            device?.close()
        } catch (e: Exception) {
            // уже закрыта
        }
        device = null
        reader?.close()
        reader = null
    }

    private fun chooseSize(c: CameraCharacteristics, height: Int): Size {
        val wanted = Size(height * 16 / 9, height)
        val sizes = c.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP)
            ?.getOutputSizes(ImageFormat.YUV_420_888) ?: return wanted
        if (sizes.contains(wanted)) return wanted
        val wide = sizes.filter { it.width * 9 == it.height * 16 && it.width <= 1920 }
        return wide.minByOrNull { abs(it.height - height) }
            ?: sizes.filter { it.width <= 1920 }.maxByOrNull { it.width * it.height }
            ?: wanted
    }

    @Suppress("DEPRECATION")
    private fun createSession() {
        val camera = device ?: return
        val imageSurface = reader?.surface ?: return
        val preview = previewSurface?.takeIf { it.isValid }
        val targets = listOfNotNull(imageSurface, preview)
        try {
            camera.createCaptureSession(targets, object : CameraCaptureSession.StateCallback() {
                override fun onConfigured(s: CameraCaptureSession) {
                    if (device !== camera) return
                    session = s
                    applyRequest()
                }

                override fun onConfigureFailed(s: CameraCaptureSession) {
                    if (device !== camera) return
                    if (preview != null) {
                        // Без картинки на экране, но передача должна идти
                        previewSurface = null
                        createSession()
                    } else {
                        cameraFailed(openId)
                    }
                }
            }, camHandler)
        } catch (e: Exception) {
            if (preview != null) {
                previewSurface = null
                createSession()
            } else {
                cameraFailed(openId)
            }
        }
    }

    /** Собирает постоянный запрос кадров с текущими зумом, фонариком и фокусом. */
    private fun applyRequest(triggerFocus: Boolean = false) {
        val camera = device ?: return
        val s = session ?: return
        val c = chars ?: return
        val imageSurface = reader?.surface ?: return
        try {
            val b = camera.createCaptureRequest(CameraDevice.TEMPLATE_RECORD)
            b.addTarget(imageSurface)
            previewSurface?.takeIf { it.isValid }?.let { b.addTarget(it) }

            // Ровные 30 к/с: иначе в полутьме камера сама снижает частоту
            val ranges = c.get(CameraCharacteristics.CONTROL_AE_AVAILABLE_TARGET_FPS_RANGES)
            val fps = ranges?.firstOrNull { it.lower == 30 && it.upper == 30 }
                ?: ranges?.filter { it.upper <= 30 }?.maxWithOrNull(compareBy({ it.upper }, { it.lower }))
            if (fps != null) b.set(CaptureRequest.CONTROL_AE_TARGET_FPS_RANGE, fps)

            if (Build.VERSION.SDK_INT >= 30 && zoomRange.upper > zoomRange.lower) {
                b.set(CaptureRequest.CONTROL_ZOOM_RATIO, zoom)
            }
            b.set(CaptureRequest.CONTROL_AE_MODE, CameraMetadata.CONTROL_AE_MODE_ON)
            b.set(
                CaptureRequest.FLASH_MODE,
                if (torch && hasFlash) CameraMetadata.FLASH_MODE_TORCH else CameraMetadata.FLASH_MODE_OFF
            )

            val afModes = c.get(CameraCharacteristics.CONTROL_AF_AVAILABLE_MODES) ?: IntArray(0)
            val area = focusArea
            if (area != null && afModes.contains(CameraMetadata.CONTROL_AF_MODE_AUTO)) {
                b.set(CaptureRequest.CONTROL_AF_MODE, CameraMetadata.CONTROL_AF_MODE_AUTO)
                if ((c.get(CameraCharacteristics.CONTROL_MAX_REGIONS_AF) ?: 0) > 0) {
                    b.set(CaptureRequest.CONTROL_AF_REGIONS, arrayOf(area))
                }
                if ((c.get(CameraCharacteristics.CONTROL_MAX_REGIONS_AE) ?: 0) > 0) {
                    b.set(CaptureRequest.CONTROL_AE_REGIONS, arrayOf(area))
                }
            } else if (afModes.contains(CameraMetadata.CONTROL_AF_MODE_CONTINUOUS_VIDEO)) {
                b.set(CaptureRequest.CONTROL_AF_MODE, CameraMetadata.CONTROL_AF_MODE_CONTINUOUS_VIDEO)
            }
            s.setRepeatingRequest(b.build(), null, camHandler)
            if (triggerFocus && area != null) {
                // Сначала сбрасываем прошлую наводку, затем запускаем новую
                b.set(CaptureRequest.CONTROL_AF_TRIGGER, CameraMetadata.CONTROL_AF_TRIGGER_CANCEL)
                s.capture(b.build(), null, camHandler)
                b.set(CaptureRequest.CONTROL_AF_TRIGGER, CameraMetadata.CONTROL_AF_TRIGGER_START)
                s.capture(b.build(), null, camHandler)
            }
        } catch (e: Exception) {
            // Сессия закрылась между проверкой и запросом — её пересоздаст следующий шаг
        }
    }

    private fun publishControls() {
        StreamState.zoom = zoom
        StreamState.zoomMin = zoomRange.lower
        StreamState.zoomMax = zoomRange.upper
        StreamState.torch = torch && hasFlash
        StreamState.changed()
        pushState()
    }

    // --- управление с экрана ------------------------------------------------

    /** Отдаёт или забирает поверхность предпросмотра; сессия камеры пересоздаётся. */
    fun setPreviewSurface(surface: Surface?) {
        camHandler.post {
            if (previewSurface == null && surface == null) return@post
            previewSurface = surface
            if (device != null) {
                try {
                    session?.close()
                } catch (e: Exception) {
                    // уже закрыта
                }
                session = null
                createSession()
            }
        }
    }

    /** Шаг зума: direction > 0 приближает, < 0 отдаляет. */
    fun zoomStep(direction: Int) {
        camHandler.post {
            var next = if (direction > 0) zoom * ZOOM_STEP else zoom / ZOOM_STEP
            if (abs(next - 1f) < 0.08f) next = 1f
            next = next.coerceIn(zoomRange.lower, zoomRange.upper)
            if (next != zoom) {
                zoom = next
                applyRequest()
                publishControls()
            }
        }
    }

    fun setTorch(on: Boolean) {
        camHandler.post {
            if (!hasFlash) return@post
            torch = on
            applyRequest()
            publishControls()
        }
    }

    private val releaseFocus = Runnable {
        focusArea = null
        applyRequest()
    }

    /** На сколько градусов по часовой повернуть кадр матрицы, чтобы он стоял ровно. */
    private fun currentTurn(): Int =
        if (frontFacing) (sensorOrientation - deviceDegrees + 360) % 360
        else (sensorOrientation + deviceDegrees) % 360

    /**
     * Наводит фокус на точку ровной картинки (доли ширины и высоты, 0..1).
     * fromScreen: точка взята с экрана телефона, где интерфейс всегда портретный.
     */
    fun focusAt(x: Float, y: Float, fromScreen: Boolean) {
        camHandler.post {
            val c = chars ?: return@post
            val active = c.get(CameraCharacteristics.SENSOR_INFO_ACTIVE_ARRAY_SIZE) ?: return@post
            // Переводим точку ровной картинки в координаты матрицы
            val (sx, sy) = when (if (fromScreen) sensorOrientation else currentTurn()) {
                90 -> y to 1f - x
                180 -> 1f - x to 1f - y
                270 -> 1f - y to x
                else -> x to y
            }
            val half = (active.width() * 0.08f).toInt()
            val cx = (active.width() * sx).toInt().coerceIn(half, active.width() - half)
            val cy = (active.height() * sy).toInt().coerceIn(half, active.height() - half)
            focusArea = MeteringRectangle(
                cx - half, cy - half, half * 2, half * 2, MeteringRectangle.METERING_WEIGHT_MAX
            )
            applyRequest(triggerFocus = true)
            camHandler.removeCallbacks(releaseFocus)
            camHandler.postDelayed(releaseFocus, 4000)
        }
    }

    fun reloadQuality() {
        quality = prefs.quality
        StreamState.changed()
        pushState()
    }

    // --- управление с компьютера -------------------------------------------

    /** Отправляет на ПК список камер и текущие настройки, чтобы там были те же кнопки. */
    private fun pushState() {
        encHandler.post {
            val out = output ?: return@post
            val cameras = JSONArray()
            for (c in StreamState.cameras) cameras.put(JSONObject().put("id", c.id).put("label", c.label))
            val body = JSONObject()
                .put("cameras", cameras)
                .put("camera", StreamState.activeCamera)
                .put("zoom", StreamState.zoom.toDouble())
                .put("zoomMin", StreamState.zoomMin.toDouble())
                .put("zoomMax", StreamState.zoomMax.toDouble())
                .put("torch", StreamState.torch)
                .put("hasFlash", StreamState.hasFlash)
                .put("resolution", prefs.resolution)
                .put("quality", prefs.quality)
                .toString().toByteArray(Charsets.UTF_8)
            val n = body.size
            // Тот же заголовок, что у кадра; байт 0xFF вместо поворота означает «состояние»
            val head = byteArrayOf((n ushr 24).toByte(), (n ushr 16).toByte(), (n ushr 8).toByte(), n.toByte(), 0xFF.toByte())
            try {
                out.write(head)
                out.write(body)
                out.flush()
            } catch (e: IOException) {
                closeConnection()
            }
        }
    }

    /** Читает команды ПК: по одной JSON-строке на команду. */
    private fun readCommands(s: Socket) {
        try {
            val reader = BufferedReader(InputStreamReader(s.getInputStream(), Charsets.UTF_8))
            while (running) {
                val line = reader.readLine() ?: break
                try {
                    handleCommand(JSONObject(line))
                } catch (e: Exception) {
                    // непонятную команду пропускаем
                }
            }
        } catch (e: IOException) {
            // соединение закрыто
        }
        if (socket === s) closeConnection()
    }

    private fun handleCommand(c: JSONObject) {
        when (c.optString("cmd")) {
            "camera" -> {
                prefs.cameraId = c.optString("id")
                reopen()
            }
            "resolution" -> {
                val value = c.optInt("value")
                if (value == 720 || value == 1080) {
                    prefs.resolution = value
                    reopen()
                }
            }
            "quality" -> {
                prefs.quality = c.optInt("value", 80).coerceIn(30, 95)
                reloadQuality()
            }
            "zoom" -> zoomStep(c.optInt("dir"))
            "torch" -> setTorch(c.optBoolean("on"))
            "focus" -> focusAt(c.optDouble("x", 0.5).toFloat(), c.optDouble("y", 0.5).toFloat(), false)
        }
    }

    /** Разрывает соединение, чтобы заново найти компьютер (например, сменился адрес). */
    fun reconnect() {
        closeConnection()
    }

    // --- кодирование и отправка --------------------------------------------

    private fun onFrame(image: Image) {
        gotFrame = true
        val out = output ?: return
        val w = image.width
        val h = image.height
        if (w % 2 != 0 || h % 2 != 0) return
        toNv21(image, w, h)
        jpeg.reset()
        YuvImage(nv21, ImageFormat.NV21, w, h, null).compressToJpeg(Rect(0, 0, w, h), quality, jpeg)
        val size = jpeg.size()
        val turn = currentTurn()
        header[0] = (size ushr 24).toByte()
        header[1] = (size ushr 16).toByte()
        header[2] = (size ushr 8).toByte()
        header[3] = size.toByte()
        header[4] = (turn / 90 and 3).toByte()
        try {
            writeStarted = SystemClock.elapsedRealtime()
            out.write(header)
            jpeg.writeTo(out)
            out.flush()
            writeStarted = 0L
        } catch (e: IOException) {
            writeStarted = 0L
            closeConnection()
            return
        }
        frames++
        val now = SystemClock.elapsedRealtime()
        if (now - statsTime >= 1000) {
            StreamState.fps = (frames * 1000L / (now - statsTime).coerceAtLeast(1)).toInt()
            StreamState.width = w
            StreamState.height = h
            frames = 0
            statsTime = now
            StreamState.changed()
        }
    }

    /** YUV_420_888 -> NV21 с учётом отступов строк и шага пикселей на разных телефонах. */
    private fun toNv21(image: Image, w: Int, h: Int) {
        val need = w * h * 3 / 2
        if (nv21.size != need) nv21 = ByteArray(need)
        val yPlane = image.planes[0]
        val uPlane = image.planes[1]
        val vPlane = image.planes[2]

        var pos = 0
        val yBuf = yPlane.buffer
        val yStride = yPlane.rowStride
        if (yStride == w) {
            yBuf.position(0)
            yBuf.get(nv21, 0, w * h)
            pos = w * h
        } else {
            for (row in 0 until h) {
                yBuf.position(row * yStride)
                yBuf.get(nv21, pos, w)
                pos += w
            }
        }

        val cw = w / 2
        val ch = h / 2
        val vBuf = vPlane.buffer
        val uBuf = uPlane.buffer
        val vStep = vPlane.pixelStride
        val uStep = uPlane.pixelStride
        val vLen = (cw - 1) * vStep + 1
        val uLen = (cw - 1) * uStep + 1
        if (rowV.size < vLen) rowV = ByteArray(vLen)
        if (rowU.size < uLen) rowU = ByteArray(uLen)
        for (row in 0 until ch) {
            vBuf.position(row * vPlane.rowStride)
            vBuf.get(rowV, 0, vLen)
            uBuf.position(row * uPlane.rowStride)
            uBuf.get(rowU, 0, uLen)
            var vi = 0
            var ui = 0
            for (col in 0 until cw) {
                nv21[pos++] = rowV[vi]
                nv21[pos++] = rowU[ui]
                vi += vStep
                ui += uStep
            }
        }
    }

    // --- сеть ---------------------------------------------------------------

    private fun networkLoop() {
        while (running) {
            if (socket == null) {
                setStatus(Status.SEARCHING, "")
                val target = findComputer()
                if (target != null && running) connect(target)
                else sleep(700)
            } else {
                // Запись зависла (пропал Wi-Fi): рвём соединение, чтобы начать поиск заново
                val started = writeStarted
                if (started != 0L && SystemClock.elapsedRealtime() - started > 4000) closeConnection()
                sleep(500)
            }
        }
    }

    private class Target(val address: InetAddress, val port: Int, val name: String)

    private fun findComputer(): Target? {
        val manual = prefs.host.trim()
        if (manual.isNotEmpty()) {
            return try {
                Target(InetAddress.getByName(manual), TCP_PORT, manual)
            } catch (e: Exception) {
                null
            }
        }
        return try {
            DatagramSocket().use { udp ->
                udp.broadcast = true
                udp.soTimeout = 700
                val ask = "PCAM?".toByteArray()
                for (address in broadcastAddresses()) {
                    try {
                        udp.send(DatagramPacket(ask, ask.size, address, UDP_PORT))
                    } catch (e: IOException) {
                        // у этого интерфейса нет выхода в сеть
                    }
                }
                val buf = ByteArray(256)
                val packet = DatagramPacket(buf, buf.size)
                udp.receive(packet)
                val n = packet.length
                if (n < 7 || String(buf, 0, 5) != "PCAM!") return null
                val port = (buf[5].toInt() and 0xff shl 8) or (buf[6].toInt() and 0xff)
                Target(packet.address, port, String(buf, 7, n - 7, Charsets.UTF_8))
            }
        } catch (e: IOException) {
            null
        }
    }

    private fun broadcastAddresses(): List<InetAddress> {
        val result = ArrayList<InetAddress>()
        try {
            for (ni in NetworkInterface.getNetworkInterfaces()) {
                if (!ni.isUp || ni.isLoopback) continue
                for (ia in ni.interfaceAddresses) ia.broadcast?.let { result.add(it) }
            }
        } catch (e: Exception) {
            // список интерфейсов недоступен — останется общий адрес
        }
        result.add(InetAddress.getByName("255.255.255.255"))
        return result
    }

    private fun connect(target: Target) {
        setStatus(Status.CONNECTING, target.name)
        try {
            val s = Socket()
            s.tcpNoDelay = true
            s.sendBufferSize = 512 * 1024
            s.connect(InetSocketAddress(target.address, target.port), 2500)
            val out = s.getOutputStream()
            val name = deviceName().toByteArray(Charsets.UTF_8)
            out.write(byteArrayOf('P'.code.toByte(), 'C'.code.toByte(), 'A'.code.toByte(), 'M'.code.toByte(),
                1, (name.size ushr 8).toByte(), name.size.toByte()))
            out.write(name)
            out.flush()
            synchronized(socketLock) {
                socket = s
                output = out
            }
            statsTime = SystemClock.elapsedRealtime()
            frames = 0
            setStatus(Status.LIVE, target.name)
            pushState()
            thread(name = "phonecam-cmd") { readCommands(s) }
        } catch (e: IOException) {
            closeConnection()
            sleep(1000)
        }
    }

    private fun closeConnection() {
        synchronized(socketLock) {
            output = null
            try {
                socket?.close()
            } catch (e: IOException) {
                // уже закрыт
            }
            socket = null
        }
        StreamState.fps = 0
        if (running) setStatus(Status.SEARCHING, "")
    }

    private fun setStatus(status: Status, pcName: String) {
        if (StreamState.status == status && StreamState.pcName == pcName) return
        StreamState.status = status
        StreamState.pcName = pcName
        StreamState.changed()
    }

    private fun deviceName(): String {
        val custom = Settings.Global.getString(contentResolver, "device_name")
        return if (!custom.isNullOrBlank()) custom else "${Build.MANUFACTURER} ${Build.MODEL}"
    }

    private fun sleep(ms: Long) {
        try {
            Thread.sleep(ms)
        } catch (e: InterruptedException) {
            // выходим по флагу running
        }
    }

    companion object {
        const val TCP_PORT = 47801
        const val UDP_PORT = 47800
        private const val CHANNEL = "stream"
        private const val ACTION_STOP = "app.phonecam.STOP"
        private const val ZOOM_STEP = 1.25f

        @Volatile var instance: StreamService? = null

        fun start(context: Context) {
            ContextCompat.startForegroundService(context, Intent(context, StreamService::class.java))
        }

        fun stop(context: Context) {
            context.stopService(Intent(context, StreamService::class.java))
        }
    }
}
