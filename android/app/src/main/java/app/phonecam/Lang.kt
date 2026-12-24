package app.phonecam

import android.content.Context
import android.content.res.Configuration
import java.util.Locale

/** Language of the app: English, or Russian if it was chosen in the settings. The language of the phone does not matter. */
object Lang {
    const val EN = "en"
    const val RU = "ru"

    /** The same context, but its texts come in the chosen language. */
    fun wrap(base: Context): Context {
        val config = Configuration(base.resources.configuration)
        config.setLocale(Locale.forLanguageTag(Prefs(base).lang))
        return base.createConfigurationContext(config)
    }
}
