package example

import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Test

class TextTest {
    @Test
    fun initialsSkipsExtraSpaces() {
        assertEquals("AKL", initials("ada  king lovelace"))
    }

    @Test
    fun shoutUpperCases() {
        assertEquals("HI!", shout("hi"))
    }
}
