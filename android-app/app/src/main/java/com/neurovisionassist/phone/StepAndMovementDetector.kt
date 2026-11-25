package com.neurovisionassist.phone

import android.util.Log
import kotlin.math.sqrt

class StepAndMovementDetector(
    private val onStateUpdate: (TrackingUiState.() -> TrackingUiState) -> Unit,
    private val onStepDetected: ((Float) -> Unit)? = null,
) {
    var isTesting = false
        private set

    private var stepCount = 0
    private var estimatedDistanceMeters = 0f
    private var lastStepLengthMeters = 0f
    private var motionState = "Stopped"
    private var lastStepIntervalMs = 0L

    private val accelWindow = FloatArray(20)
    private var windowIndex = 0
    private var windowFilled = false

    fun startTest() {
        isTesting = true
        resetCounts()
        Log.d(TAG, "Movement test started.")
    }

    fun stopTest() {
        isTesting = false
        motionState = "Stopped"
        updateUi()
        Log.d(TAG, "Movement test stopped. Total steps: $stepCount, Distance: ${"%.2f".format(estimatedDistanceMeters)}m")
    }

    fun resetTest() {
        resetCounts()
        Log.d(TAG, "Movement test reset.")
    }

    private fun resetCounts() {
        stepCount = 0
        estimatedDistanceMeters = 0f
        lastStepLengthMeters = 0f
        lastStepIntervalMs = 0L
        motionState = if (isTesting) "Stationary" else "Stopped"
        windowIndex = 0
        windowFilled = false
        updateUi()
    }

    fun processSensors(
        accel: VectorReading?,
        gyro: VectorReading?,
        heading: Float?,
    ) {
        if (accel == null) return

        val accelMag = sqrt(accel.x * accel.x + accel.y * accel.y + accel.z * accel.z)
        val gyroMag = if (gyro != null) sqrt(gyro.x * gyro.x + gyro.y * gyro.y + gyro.z * gyro.z) else 0f

        accelWindow[windowIndex] = accelMag
        windowIndex = (windowIndex + 1) % accelWindow.size
        if (windowIndex == 0) windowFilled = true

        val variance = calculateVariance(accelWindow, if (windowFilled) accelWindow.size else windowIndex)
        val isStationary = variance < STATIONARY_VARIANCE_THRESHOLD && gyroMag < STATIONARY_GYRO_THRESHOLD

        if (isStationary) {
            if (motionState != "Stationary") {
                motionState = "Stationary"
                Log.d(TAG, "Motion state changed to: Stationary")
            }
            updateUi()
            return
        } else {
            if (motionState != "Walking") {
                motionState = "Walking"
                Log.d(TAG, "Motion state changed to: Walking")
            }
        }

        updateUi()
    }

    fun processStepCount(newSteps: Int) {
        if (!isTesting || newSteps <= 0) return

        stepCount += newSteps
        estimatedDistanceMeters = StepDistance.metersForSteps(stepCount)
        lastStepLengthMeters = StepDistance.STRIDE_LENGTH_METERS
        updateUi()
        for (step in 0 until newSteps) {
            onStepDetected?.invoke(StepDistance.STRIDE_LENGTH_METERS)
        }
    }

    private fun calculateVariance(data: FloatArray, size: Int): Float {
        if (size <= 1) return 0f
        var sum = 0f
        for (i in 0 until size) sum += data[i]
        val mean = sum / size
        var varianceSum = 0f
        for (i in 0 until size) {
            val diff = data[i] - mean
            varianceSum += diff * diff
        }
        return varianceSum / size
    }

    private fun updateUi() {
        onStateUpdate {
            copy(
                movementTest = movementTest.copy(
                    isTesting = isTesting,
                    stepCount = stepCount,
                    estimatedDistanceMeters = estimatedDistanceMeters,
                    lastStepLengthMeters = lastStepLengthMeters,
                    motionState = motionState,
                    stepIntervalMs = lastStepIntervalMs,
                ),
            )
        }
    }

    companion object {
        private const val TAG = "MovementTracker"
        private const val STATIONARY_VARIANCE_THRESHOLD = 0.25f
        private const val STATIONARY_GYRO_THRESHOLD = 0.5f
    }
}

object StepDistance {
    const val STRIDE_LENGTH_METERS = 0.48f

    fun metersForSteps(steps: Int): Float = steps.coerceAtLeast(0) * STRIDE_LENGTH_METERS
}