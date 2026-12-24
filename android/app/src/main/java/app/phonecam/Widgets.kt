package app.phonecam

import android.content.Context
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.Typeface
import android.util.AttributeSet
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView

private const val TEXT = 0xFFEDEDED.toInt()
private const val MUTED = 0xFF85858B.toInt()
private const val RAISED = 0xFF232325.toInt()
private const val PAGE = 0xFF141415.toInt()
private const val LIVE = 0xFFE5484D.toInt()

fun View.dp(value: Float): Float = value * resources.displayMetrics.density
fun View.dp(value: Int): Int = (value * resources.displayMetrics.density + 0.5f).toInt()

/** The lamp: a red dot while live, an empty ring while waiting. */
class TallyView @JvmOverloads constructor(context: Context, attrs: AttributeSet? = null) : View(context, attrs) {
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG)
    var live = false
        set(value) {
            if (field != value) {
                field = value
                invalidate()
            }
        }

    override fun onDraw(canvas: Canvas) {
        val cx = width / 2f
        val cy = height / 2f
        if (live) {
            paint.style = Paint.Style.FILL
            paint.color = LIVE
            canvas.drawCircle(cx, cy, dp(5f), paint)
        } else {
            paint.style = Paint.Style.STROKE
            paint.strokeWidth = dp(1.5f)
            paint.color = MUTED
            canvas.drawCircle(cx, cy, dp(4.25f), paint)
        }
    }
}

/** Corners of a viewfinder over the picture. */
class MarksView @JvmOverloads constructor(context: Context, attrs: AttributeSet? = null) : View(context, attrs) {
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        color = 0x96EDEDED.toInt()
    }

    override fun onDraw(canvas: Canvas) {
        paint.strokeWidth = dp(1.5f)
        val inset = dp(16f)
        val len = dp(16f)
        val l = inset
        val t = inset
        val r = width - inset
        val b = height - inset
        for ((x, y, dx, dy) in listOf(
            floatArrayOf(l, t, 1f, 1f), floatArrayOf(r, t, -1f, 1f),
            floatArrayOf(l, b, 1f, -1f), floatArrayOf(r, b, -1f, -1f)
        )) {
            canvas.drawLine(x, y, x + len * dx, y, paint)
            canvas.drawLine(x, y, x, y + len * dy, paint)
        }
        if (focusX >= 0f) {
            val half = dp(28f)
            paint.color = 0xFFEDEDED.toInt()
            canvas.drawRect(focusX - half, focusY - half, focusX + half, focusY + half, paint)
            paint.color = 0x96EDEDED.toInt()
        }
    }

    private var focusX = -1f
    private var focusY = -1f
    private val hideFocus = Runnable {
        focusX = -1f
        invalidate()
    }

    /** Shows the focus frame where the screen was tapped, for a short time. */
    fun showFocus(x: Float, y: Float) {
        focusX = x
        focusY = y
        invalidate()
        removeCallbacks(hideFocus)
        postDelayed(hideFocus, 1200)
    }
}

private operator fun FloatArray.component1() = this[0]
private operator fun FloatArray.component2() = this[1]
private operator fun FloatArray.component3() = this[2]
private operator fun FloatArray.component4() = this[3]

/** An on/off switch. */
class ToggleView @JvmOverloads constructor(context: Context, attrs: AttributeSet? = null) : View(context, attrs) {
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG)
    var onChange: ((Boolean) -> Unit)? = null
    var checked = false
        set(value) {
            field = value
            invalidate()
        }

    init {
        isClickable = true
        setOnClickListener {
            checked = !checked
            onChange?.invoke(checked)
        }
    }

    override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
        setMeasuredDimension(dp(44), dp(24))
    }

    override fun onDraw(canvas: Canvas) {
        val h = height.toFloat()
        val w = width.toFloat()
        paint.style = Paint.Style.FILL
        paint.color = if (checked) TEXT else RAISED
        canvas.drawRoundRect(0f, 0f, w, h, h / 2, h / 2, paint)
        paint.color = if (checked) PAGE else MUTED
        val radius = h / 2 - dp(4f)
        canvas.drawCircle(if (checked) w - h / 2 else h / 2, h / 2, radius, paint)
    }
}

/** Fills the container with a button for each option; exactly one is always chosen. */
fun <T> buildSegmented(
    container: LinearLayout,
    options: List<Pair<String, T>>,
    selected: T,
    onPick: (T) -> Unit,
) {
    container.removeAllViews()
    val views = ArrayList<TextView>()
    for ((label, value) in options) {
        val item = TextView(container.context).apply {
            text = label
            gravity = Gravity.CENTER
            maxLines = 1
            // A long word on a narrow phone or with large system fonts gets smaller, not cut
            setAutoSizeTextTypeUniformWithConfiguration(8, 13, 1, TypedValue.COMPLEX_UNIT_SP)
            typeface = Typeface.DEFAULT
            setBackgroundResource(R.drawable.seg_item)
            setTextColor(container.context.getColorStateList(R.color.seg_text))
            isSelected = value == selected
            setOnClickListener {
                if (!isSelected) {
                    views.forEach { it.isSelected = it === this }
                    onPick(value)
                }
            }
        }
        views.add(item)
        container.addView(item, LinearLayout.LayoutParams(0, container.dp(36), 1f))
    }
}

/** A frame with the shape of the picture (9:16, the phone is held upright) that fits into the free space. */
class AspectFrame @JvmOverloads constructor(context: Context, attrs: AttributeSet? = null) :
    FrameLayout(context, attrs) {
    override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
        val maxW = MeasureSpec.getSize(widthMeasureSpec)
        val maxH = MeasureSpec.getSize(heightMeasureSpec)
        var w = maxW
        var h = w * 16 / 9
        if (h > maxH) {
            h = maxH
            w = h * 9 / 16
        }
        super.onMeasure(
            MeasureSpec.makeMeasureSpec(w, MeasureSpec.EXACTLY),
            MeasureSpec.makeMeasureSpec(h, MeasureSpec.EXACTLY)
        )
    }
}

/**
 * Holds the settings. On a small screen it takes less than it needs and scrolls,
 * so that the picture above and the buttons below keep their place.
 */
class SettingsScroll @JvmOverloads constructor(context: Context, attrs: AttributeSet? = null) :
    ScrollView(context, attrs) {
    override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
        val free = MeasureSpec.getSize(heightMeasureSpec) - dp(PICTURE + BUTTONS)
        super.onMeasure(
            widthMeasureSpec,
            MeasureSpec.makeMeasureSpec(free.coerceAtLeast(dp(LEAST)), MeasureSpec.AT_MOST)
        )
    }

    private companion object {
        const val PICTURE = 240
        const val BUTTONS = 76
        const val LEAST = 150
    }
}
