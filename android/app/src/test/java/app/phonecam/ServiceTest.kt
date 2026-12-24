package app.phonecam

import android.Manifest
import android.content.Context
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraDevice
import android.hardware.camera2.CameraManager
import android.hardware.camera2.CameraMetadata
import android.os.HandlerThread
import android.util.SizeF
import java.io.ByteArrayOutputStream
import java.io.OutputStream
import java.time.Duration
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNotSame
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.android.controller.ServiceController
import org.robolectric.annotation.Config
import org.robolectric.shadows.ShadowCameraCharacteristics

/** Checks how the service treats cameras, with made-up ones. It does not use the network. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class ServiceTest {
    private val app get() = RuntimeEnvironment.getApplication()
    private val cameras get() = shadowOf(app.getSystemService(Context.CAMERA_SERVICE) as CameraManager)
    private lateinit var controller: ServiceController<StreamService>
    private lateinit var service: StreamService

    @Before
    fun start() {
        shadowOf(app).grantPermissions(Manifest.permission.CAMERA)
        val saved = app.getSharedPreferences("phonecam", Context.MODE_PRIVATE)
        // A name that does not exist: the service must not find a real computer from a test
        saved.edit().clear().putString("host", "phonecam.invalid").commit()
        camera("0", CameraMetadata.LENS_FACING_BACK, 5.4f)
        camera("1", CameraMetadata.LENS_FACING_FRONT, 3f)
        camera("2", CameraMetadata.LENS_FACING_BACK, 1.8f)
        camera("3", CameraMetadata.LENS_FACING_BACK, 14f)
        camera("4", CameraMetadata.LENS_FACING_BACK, 5.5f)
        controller = Robolectric.buildService(StreamService::class.java).create()
        service = controller.get()
        settle()
    }

    @After
    fun stop() {
        controller.destroy()
        settle()
        assertNull("the camera is closed with the service", device)
    }

    @Test
    fun camerasGetTheirKinds() {
        val found = StreamState.cameras.associate { it.id to (it.kind to it.number) }
        assertEquals(CameraKind.MAIN to 1, found["0"])
        assertEquals(CameraKind.FRONT to 1, found["1"])
        assertEquals(CameraKind.WIDE to 1, found["2"])
        assertEquals(CameraKind.TELE to 1, found["3"])
        assertEquals(CameraKind.BACK to 2, found["4"])
        assertEquals(5, found.size)
        assertEquals("0", StreamState.activeCamera)
    }

    @Test
    fun cameraTakenByAnotherAppComesBack() {
        val first = device
        assertNotNull(first)
        cameras.triggerDisconnect()
        settle()
        assertNull(device)
        assertEquals(Problem.BUSY, StreamState.problem)
        settle(2100)
        assertNotNull("the camera is opened again", device)
        assertNotSame(first, device)
    }

    @Test
    fun busyCameraStaysInTheList() {
        val other = StreamState.cameras.first { it.id != service.peek<String>("mainId") }.id
        fail(other, CameraDevice.StateCallback.ERROR_CAMERA_IN_USE)
        assertEquals(Problem.BUSY, StreamState.problem)
        assertTrue(StreamState.cameras.any { it.id == other })
        fail(other, CameraDevice.StateCallback.ERROR_CAMERA_DEVICE)
        assertTrue("a camera that never works leaves the list", StreamState.cameras.none { it.id == other })
        assertEquals(R.string.camera_blocked, StreamState.message)
    }

    @Test
    fun quickSwitchLeavesOneCameraOpen() {
        repeat(3) { service.reopen() }
        settle()
        val open = service.peek<Any>("manager").let {
            val field = Class.forName("org.robolectric.shadows.ShadowCameraManager").getDeclaredField("createdCameras")
            field.isAccessible = true
            (field.get(null) as Set<*>).filterIsInstance<CameraDevice>().filter { c -> isOpen(c) }
        }
        assertEquals(listOf(device), open)
    }

    @Test
    fun stateForTheComputerNamesTheCameras() {
        val sent = ByteArrayOutputStream()
        service.poke("output", sent)
        service.reloadQuality()
        settle()
        service.poke("output", null)
        val bytes = sent.toByteArray()
        assertEquals(0xFF, bytes[4].toInt() and 0xFF)
        assertEquals(bytes.size - 5, bytes.take(4).fold(0) { n, b -> (n shl 8) or (b.toInt() and 0xFF) })
        val list = JSONObject(String(bytes, 5, bytes.size - 5, Charsets.UTF_8)).getJSONArray("cameras")
        val front = (0 until list.length()).map { list.getJSONObject(it) }.first { it.getString("id") == "1" }
        assertEquals("front", front.getString("kind"))
        assertEquals(1, front.getInt("n"))
        // Version 1.0 for the computer shows this text as it is
        assertEquals("Фронт", front.getString("label"))
    }

    // --- helpers ------------------------------------------------------------

    private val device get() = service.peek<CameraDevice?>("device")

    private fun camera(id: String, facing: Int, focal: Float) {
        val c = ShadowCameraCharacteristics.newCameraCharacteristics()
        shadowOf(c).apply {
            set(CameraCharacteristics.LENS_FACING, facing)
            set(CameraCharacteristics.LENS_INFO_AVAILABLE_FOCAL_LENGTHS, floatArrayOf(focal))
            set(CameraCharacteristics.SENSOR_INFO_PHYSICAL_SIZE, SizeF(8f, 6f))
        }
        cameras.addCamera(id, c)
    }

    private fun fail(id: String, error: Int) {
        val method = StreamService::class.java.getDeclaredMethod("cameraFailed", String::class.java, Int::class.java)
        method.isAccessible = true
        method.invoke(service, id, error)
    }

    private fun isOpen(c: CameraDevice) = try {
        c.createCaptureRequest(CameraDevice.TEMPLATE_RECORD)
        true
    } catch (e: IllegalStateException) {
        false
    }

    /** Lets both threads of the service do what is due within the given time. */
    private fun settle(ms: Long = 0) {
        for (name in listOf("camThread", "encThread", "camThread")) {
            service.peek<HandlerThread>(name).looper?.let { shadowOf(it).idleFor(Duration.ofMillis(ms)) }
        }
        shadowOf(app.mainLooper).idle()
    }

    @Suppress("UNCHECKED_CAST")
    private fun <T> StreamService.peek(name: String): T =
        StreamService::class.java.getDeclaredField(name).apply { isAccessible = true }.get(this) as T

    private fun StreamService.poke(name: String, value: OutputStream?) =
        StreamService::class.java.getDeclaredField(name).apply { isAccessible = true }.set(this, value)
}
