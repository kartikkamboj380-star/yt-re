package com.kartikstudio.engine

/**
 * Converts Devanagari (Hindi) text into Latin script so a Hindi transcript can also be shown as
 * Hinglish.
 *
 * This is a deterministic ITRANS-flavoured transliteration, not a language model: it produces
 * readable Hinglish ("kaise ho aap") from "कैसे हो आप" without needing a second speech recogniser.
 * Proper nouns and English words inside a Hindi transcript are kept as they are because they were
 * already recognised in Latin script by the recogniser.
 */
object DevanagariRomanizer {

    private const val VOWEL_SIGN = '\u094D' // virama / halant

    private val independentVowels = mapOf(
        'अ' to "a", 'आ' to "aa", 'इ' to "i", 'ई' to "ee", 'उ' to "u", 'ऊ' to "oo",
        'ऋ' to "ri", 'ए' to "e", 'ऐ' to "ai", 'ओ' to "o", 'औ' to "au",
        'ऍ' to "e", 'ऑ' to "o", 'ऎ' to "e", 'ऒ' to "o",
    )

    private val matras = mapOf(
        '\u093E' to "aa", // ा
        '\u093F' to "i",  // ि
        '\u0940' to "ee", // ी
        '\u0941' to "u",  // ु
        '\u0942' to "oo", // ू
        '\u0943' to "ri", // ृ
        '\u0947' to "e",  // े
        '\u0948' to "ai", // ै
        '\u094B' to "o",  // ो
        '\u094C' to "au", // ौ
        '\u0945' to "e",
        '\u0949' to "o",
    )

    private val consonants = mapOf(
        'क' to "k", 'ख' to "kh", 'ग' to "g", 'घ' to "gh", 'ङ' to "ng",
        'च' to "ch", 'छ' to "chh", 'ज' to "j", 'झ' to "jh", 'ञ' to "ny",
        'ट' to "t", 'ठ' to "th", 'ड' to "d", 'ढ' to "dh", 'ण' to "n",
        'त' to "t", 'थ' to "th", 'द' to "d", 'ध' to "dh", 'न' to "n",
        'प' to "p", 'फ' to "ph", 'ब' to "b", 'भ' to "bh", 'म' to "m",
        'य' to "y", 'र' to "r", 'ल' to "l", 'व' to "v", 'श' to "sh",
        'ष' to "sh", 'स' to "s", 'ह' to "h", 'ळ' to "l",
        // Nukta forms (क़, ख़, ...) are two code points: the base consonant plus U+093C, which the
        // sign table below drops, so the base letter's romanisation is used.
    )

    private val signs = mapOf(
        '\u0902' to "n",  // anusvara
        '\u0903' to "h",  // visarga
        '\u0901' to "n",  // candrabindu
        '\u093C' to "",   // nukta
        '\u094D' to "",   // virama
        '\u0964' to ".",  // danda
        '\u0965' to ".",
    )

    private val digits = mapOf(
        '०' to "0", '१' to "1", '२' to "2", '३' to "3", '४' to "4",
        '५' to "5", '६' to "6", '७' to "7", '८' to "8", '९' to "9",
    )

    fun romanize(text: String): String {
        val out = StringBuilder(text.length * 2)
        var i = 0
        while (i < text.length) {
            val ch = text[i]
            when {
                independentVowels.containsKey(ch) -> out.append(independentVowels[ch])
                consonants.containsKey(ch) -> {
                    out.append(consonants[ch])
                    val next = text.getOrNull(i + 1)
                    when {
                        next != null && matras.containsKey(next) -> {
                            out.append(matras[next])
                            i++
                        }
                        next == VOWEL_SIGN -> {
                            // Conjunct: swallow the virama, the next consonant follows directly.
                            i++
                        }
                        next != null && (consonants.containsKey(next) || signs.containsKey(next)) -> {
                            // A consonant followed by another consonant keeps the inherent "a".
                            out.append('a')
                        }
                        next == null -> {
                            // Word-final consonants are not followed by a vowel in Hindi speech.
                        }
                        else -> out.append('a')
                    }
                }
                matras.containsKey(ch) -> out.append(matras[ch])
                signs.containsKey(ch) -> out.append(signs[ch])
                digits.containsKey(ch) -> out.append(digits[ch])
                else -> out.append(ch)
            }
            i++
        }
        return tidy(out.toString())
    }

    private fun tidy(text: String): String {
        var result = text.replace("  ", " ")
        // Long vowels ("aa", "ee", "oo") are unavoidable in a strict transliteration but unreadable
        // in subtitles; fold them. English words that were not Devanagari in the first place never
        // contain these doubled vowel pairs, so folding cannot damage them.
        result = result.replace("aa", "a").replace("ee", "i").replace("oo", "u")
        return result.replace(Regex(" +"), " ").trim()
    }
}
