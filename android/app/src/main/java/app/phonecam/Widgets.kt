package app.phonecam

import android.content.Context
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.Typeface
import android.util.AttributeSet
import android.view.Gravity
import android.view.View
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.TextView

private const val TEXT = 0xFFEDEDED.toInt()
private const val MUTED = 0xFF85858B.toInt()
private const val RAISED = 0xFF232325.toInt()
private const val PAGE = 0xFF141415.toInt()
private const val LIVE = 0xFFE5484D.toInt()

fun View.dp(value: Float): Float = value * resources.displayMetrics.density
fun View.dp(value: Int): Int = (value * resources.displayMetrics.density + 0.5f).toInt()

/** Сигнальная лампа: красная точка в эфире, пустое кольцо в ожидании. */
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

/** Уголки видоискателя поверх картинки. */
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

    /** Показывает рамку наводки в точке касания на короткое время. */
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

/** Переключатель «вкл/выкл». */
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

/** Заполняет контейнер кнопками-вариантами; выбран всегда ровно один. */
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
            textSize = 13f
            maxLines = 1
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

/** Рамка с пропорциями картинки (9:16 в портретном интерфейсе), вписанная в доступное место. */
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
