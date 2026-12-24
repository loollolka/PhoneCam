package app.phonecam

import android.Manifest
import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.BitmapShader
import android.graphics.Canvas
import android.graphics.Matrix
import android.graphics.Paint
import android.graphics.Shader
import android.os.Looper
import android.view.View
import android.view.ViewGroup
import android.widget.ImageView
import android.widget.TextView
import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.android.controller.ActivityController
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowLooper

/**
 * Checks the screen without a phone and draws it for the README, with a drawn scene in place of the camera:
 * gradlew testReleaseUnitTest -Pshots=<folder>
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [35], qualifiers = "ru-rRU-w411dp-h867dp-xxhdpi")
class ScreenTest {
    private val app get() = RuntimeEnvironment.getApplication()
    private val saved get() = app.getSharedPreferences("phonecam", Context.MODE_PRIVATE)

    @Before
    fun clean() {
        shadowOf(app).grantPermissions(Manifest.permission.CAMERA)
        saved.edit().clear().commit()
        StreamState.autoStarted = false
        StreamState.status = Status.STOPPED
        StreamState.problem = Problem.NONE
        StreamState.fps = 0
        StreamState.cameras = listOf(
            CameraOption("2", CameraKind.WIDE, 1), CameraOption("0", CameraKind.MAIN, 1),
            CameraOption("3", CameraKind.TELE, 1), CameraOption("1", CameraKind.FRONT, 1)
        )
        StreamState.activeCamera = "0"
        StreamState.hasFlash = true
        StreamState.zoomMin = 1f
        StreamState.zoomMax = 8f
        StreamState.zoom = 1f
    }

    @Test
    fun englishIsTheDefaultOnARussianPhone() {
        StreamState.status = Status.SEARCHING
        assertEquals("Looking for the computer", open().text(R.id.status))
        assertEquals("1.0×", open().text(R.id.zoomValue))
        assertEquals("en", saved.getString("lang", null))
    }

    @Test
    fun settingsOfVersion10StayRussian() {
        saved.edit().putInt("quality", 92).commit()
        StreamState.status = Status.SEARCHING
        val screen = open()
        assertEquals("Поиск компьютера", screen.text(R.id.status))
        assertEquals("1,0×", screen.text(R.id.zoomValue))
        assertEquals(92, Prefs(app).quality)
    }

    @Test
    fun languageSwitchDoesNotStartTheStreamAgain() {
        val screen = open()
        assertEquals(StreamService::class.java.name, shadowOf(app).nextStartedService.component?.className)
        screen.get().findViewById<ViewGroup>(R.id.langSeg).getChildAt(1).performClick()
        screen.recreate()
        assertEquals("Остановлено", screen.text(R.id.status))
        assertNull(shadowOf(app).nextStartedService)
    }

    @Test
    fun computerOfVersion10GetsItsRussianNames() {
        assertEquals(
            listOf("Широкая", "Основная", "Теле", "Фронт", "Задняя 2"),
            (StreamState.cameras + CameraOption("5", CameraKind.BACK, 2)).map { it.oldLabel }
        )
    }

    @Test
    fun smallScreensKeepThePictureAndTheButtons() {
        StreamState.status = Status.SEARCHING
        for (size in listOf("w411dp-h867dp-xxhdpi", "w360dp-h568dp-xhdpi", "w320dp-h485dp-hdpi")) {
            for (lang in listOf(Lang.EN, Lang.RU)) {
                RuntimeEnvironment.setQualifiers("ru-rRU-$size")
                saved.edit().putString("lang", lang).commit()
                val activity = open().get()
                val picture = activity.findViewById<View>(R.id.previewBox)
                val stop = activity.findViewById<View>(R.id.stopButton)
                val place = IntArray(2).also { stop.getLocationInWindow(it) }
                val bottom = place[1] + stop.height
                save(activity.window.decorView, "small-$size-$lang")
                assertTrue("$size: the picture is ${picture.height / picture.dp(1f)} dp high", picture.height >= picture.dp(150))
                assertTrue("$size: the buttons end at $bottom", bottom <= activity.window.decorView.height)
            }
        }
    }

    @Test
    fun pictures() {
        for (lang in listOf(Lang.EN, Lang.RU)) {
            saved.edit().putString("lang", lang).commit()
            StreamState.pcName = "MY-PC"
            StreamState.width = 1920
            StreamState.height = 1080
            StreamState.fps = 30
            saved.edit().putInt("resolution", 1080).commit()

            StreamState.status = Status.LIVE
            save(open().withScene(), "live-$lang")

            StreamState.status = Status.SEARCHING
            val searching = open()
            shadowOf(Looper.getMainLooper()).idleFor(java.time.Duration.ofSeconds(6))
            save(searching.withScene(), "searching-$lang")

            for (problem in listOf(Problem.BUSY, Problem.DISABLED, Problem.MISSING, Problem.FAILED)) {
                StreamState.status = Status.LIVE
                StreamState.problem = problem
                StreamState.fps = 0
                save(open().get().window.decorView, "problem-${problem.name.lowercase()}-$lang")
            }
            StreamState.problem = Problem.NONE
            StreamState.status = Status.STOPPED
            save(open().get().window.decorView, "stopped-$lang")
        }
    }

    // --- helpers ------------------------------------------------------------

    private fun open(): ActivityController<MainActivity> =
        Robolectric.buildActivity(MainActivity::class.java).setup().also { ShadowLooper.idleMainLooper() }

    private fun ActivityController<MainActivity>.text(id: Int) = get().findViewById<TextView>(id).text.toString()

    /** Puts the drawn scene where the phone shows its camera. */
    private fun ActivityController<MainActivity>.withScene(): View {
        val box = get().findViewById<ViewGroup>(R.id.previewBox)
        val scene = BitmapFactory.decodeStream(javaClass.classLoader!!.getResourceAsStream("scene.png"))
        val round = Bitmap.createBitmap(box.width, box.height, Bitmap.Config.ARGB_8888)
        val paint = Paint(Paint.ANTI_ALIAS_FLAG or Paint.FILTER_BITMAP_FLAG)
        paint.shader = BitmapShader(scene, Shader.TileMode.CLAMP, Shader.TileMode.CLAMP).apply {
            setLocalMatrix(Matrix().apply {
                setScale(box.width / scene.width.toFloat(), box.height / scene.height.toFloat())
            })
        }
        Canvas(round).drawRoundRect(
            0f, 0f, box.width.toFloat(), box.height.toFloat(), box.dp(14f), box.dp(14f), paint
        )
        box.addView(ImageView(get()).apply { setImageBitmap(round) }, 1)
        ShadowLooper.idleMainLooper()
        return get().window.decorView
    }

    private fun save(view: View, name: String) {
        val folder = System.getProperty("shots").orEmpty().ifEmpty { return }
        val bitmap = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
        view.draw(Canvas(bitmap))
        File(folder).mkdirs()
        File(folder, "$name.png").outputStream().use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
    }
}
