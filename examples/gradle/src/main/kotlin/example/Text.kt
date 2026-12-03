package example

/** The first letter of each word, upper-cased. */
fun initials(name: String): String =
    name.split(" ").filter { it.isNotEmpty() }.joinToString("") { it.first().uppercase() }

/** The text upper-cased with an exclamation mark. */
fun shout(text: String): String = text.uppercase() + "!"
