package com.neurovisionassist.phone

import org.junit.Assert.assertEquals
import org.junit.Test

class StepDistanceTest {
    @Test
    fun tenPhoneStepsConvertToFourPointEightMetres() {
        assertEquals(4.8f, StepDistance.metersForSteps(10), 0.0001f)
    }

    @Test
    fun negativeStepCountsDoNotCreateNegativeDistance() {
        assertEquals(0f, StepDistance.metersForSteps(-1), 0f)
    }
}
