#pragma once

#include "../model/EffectTypes.h"

#include <atomic>
#include <cstddef>

namespace eic
{

/**
 * Always-on C++ audio safety stage applied after Cmajor DSP output.
 *
 * Guarantees:
 *  1. Non-finite samples (NaN / Inf) are replaced with 0.0f and counted.
 *  2. 1-pole DC blocker (~5 Hz) removes asymmetric DC offset.
 *  3. Transparent up to 0 dBFS (1.0f), soft-knee ceiling capped strictly at +6 dBFS (2.0f).
 *  4. Smoothed global dry/wet mix and click-free bypass.
 *  5. Lock-free telemetry snapshot for UI and MCP metering.
 */
class SafetyGuard
{
public:
    static constexpr float kLinearCeiling = 1.0f;  // 0 dBFS transparent threshold
    static constexpr float kHardCeiling   = 2.0f;  // +6.02 dBFS absolute cap

    void prepare (double sampleRate);
    void reset();

    /**
     * Sanitizes wetL/wetR in-place, applies DC blocker + soft safety ceiling,
     * then blends with dryL/dryR using smoothed mix & bypass.
     */
    void processBlock (const float* dryL,
                       const float* dryR,
                       float* wetL,
                       float* wetR,
                       int numSamples,
                       float targetMix,
                       bool targetBypass);

    uint64_t getFaultCount() const noexcept { return faultCount_.load (std::memory_order_relaxed); }
    bool wasRecentlyClipped() const noexcept { return recentClip_.load (std::memory_order_relaxed); }
    float getInputRmsDb() const noexcept { return inputRmsDb_.load (std::memory_order_relaxed); }
    float getOutputRmsDb() const noexcept { return outputRmsDb_.load (std::memory_order_relaxed); }
    void resetFaultCounters() noexcept
    {
        faultCount_.store (0, std::memory_order_relaxed);
        recentClip_.store (false, std::memory_order_relaxed);
    }

    /** Copies the latest lock-free telemetry snapshot for UI display. */
    TelemetrySnapshot readTelemetry() const;

    /** Pure math helper exposed for unit testing. */
    static float applySoftCeiling (float x, bool& clipped) noexcept;

private:
    double sampleRate_ = 48000.0;
    float dcCoeff_ = 0.9993f;
    float dcPrevInL_ = 0.0f;
    float dcPrevOutL_ = 0.0f;
    float dcPrevInR_ = 0.0f;
    float dcPrevOutR_ = 0.0f;

    float smoothMix_ = 1.0f;
    float smoothActive_ = 1.0f;
    float smoothCoeff_ = 0.004f;
    bool firstBlock_ = true;

    std::atomic<uint64_t> faultCount_ { 0 };
    std::atomic<bool> recentClip_ { false };
    std::atomic<float> inputRmsDb_ { -90.0f };
    std::atomic<float> outputRmsDb_ { -90.0f };
    std::atomic<float> gainReductionDb_ { 0.0f };

    // Single audio producer and single editor-thread consumer. While the frame
    // is pending, the producer skips visualisation work and only updates meters.
    TelemetrySnapshot nextFrame_ {};
    mutable TelemetrySnapshot displayedFrame_ {};
    mutable std::atomic<bool> frameReady_ { false };
    int clipHoldBlocks_ = 0;
};

} // namespace eic
