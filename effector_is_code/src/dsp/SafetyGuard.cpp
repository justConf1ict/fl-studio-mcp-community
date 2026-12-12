#include "SafetyGuard.h"

#include <algorithm>
#include <cmath>

namespace eic
{

namespace
{
constexpr float kPi = 3.14159265358979323846f;

float linearToDb (float rms) noexcept
{
    if (rms <= 1.0e-5f)
        return -90.0f;
    return 20.0f * std::log10 (rms);
}
} // namespace

void SafetyGuard::prepare (double sampleRate)
{
    sampleRate_ = sampleRate > 1000.0 ? sampleRate : 48000.0;
    // 5 Hz 1-pole DC blocker: R = exp(-2 * pi * fc / fs)
    dcCoeff_ = static_cast<float> (std::exp (-2.0 * kPi * 5.0 / sampleRate_));
    // ~10 ms exponential parameter smoother
    smoothCoeff_ = static_cast<float> (1.0 - std::exp (-1.0 / (0.010 * sampleRate_)));
    reset();
}

void SafetyGuard::reset()
{
    dcPrevInL_ = dcPrevOutL_ = 0.0f;
    dcPrevInR_ = dcPrevOutR_ = 0.0f;
    smoothMix_ = 1.0f;
    smoothActive_ = 1.0f;
    firstBlock_ = true;
    clipHoldBlocks_ = 0;
    inputRmsDb_.store (-90.0f, std::memory_order_relaxed);
    outputRmsDb_.store (-90.0f, std::memory_order_relaxed);
    gainReductionDb_.store (0.0f, std::memory_order_relaxed);
    recentClip_.store (false, std::memory_order_relaxed);
}

float SafetyGuard::applySoftCeiling (float x, bool& clipped) noexcept
{
    const float ax = std::fabs (x);
    if (ax <= kLinearCeiling)
        return x;

    clipped = true;
    const float excess = ax - kLinearCeiling;
    const float headroom = kHardCeiling - kLinearCeiling; // 1.0f
    const float limited = kLinearCeiling + headroom * std::tanh (excess / headroom);
    const float clamped = limited > kHardCeiling ? kHardCeiling : limited;
    return x < 0.0f ? -clamped : clamped;
}

void SafetyGuard::processBlock (const float* dryL,
                                const float* dryR,
                                float* wetL,
                                float* wetR,
                                int numSamples,
                                float targetMix,
                                bool targetBypass)
{
    if (numSamples <= 0)
        return;

    const float clampedMix = std::clamp (targetMix, 0.0f, 1.0f);
    const float targetActive = targetBypass ? 0.0f : 1.0f;
    if (firstBlock_)
    {
        smoothMix_ = clampedMix;
        smoothActive_ = targetActive;
        firstBlock_ = false;
    }

    uint64_t blockFaults = 0;
    bool blockClipped = false;
    double drySqSum = 0.0;
    double outSqSum = 0.0;

    for (int i = 0; i < numSamples; ++i)
    {
        const float dL = (dryL != nullptr && std::isfinite (dryL[i])) ? dryL[i] : 0.0f;
        const float dR = (dryR != nullptr && std::isfinite (dryR[i])) ? dryR[i] : dL;

        float wL = wetL[i];
        float wR = wetR[i];

        if (! std::isfinite (wL))
        {
            wL = 0.0f;
            ++blockFaults;
        }
        if (! std::isfinite (wR))
        {
            wR = 0.0f;
            ++blockFaults;
        }

        // DC blocker
        const float hpL = wL - dcPrevInL_ + dcCoeff_ * dcPrevOutL_;
        dcPrevInL_ = wL;
        dcPrevOutL_ = std::isfinite (hpL) ? hpL : 0.0f;

        const float hpR = wR - dcPrevInR_ + dcCoeff_ * dcPrevOutR_;
        dcPrevInR_ = wR;
        dcPrevOutR_ = std::isfinite (hpR) ? hpR : 0.0f;

        // Soft ceiling (+6 dBFS absolute cap)
        const float safeL = applySoftCeiling (dcPrevOutL_, blockClipped);
        const float safeR = applySoftCeiling (dcPrevOutR_, blockClipped);

        // Smooth dry/wet mix and bypass
        smoothMix_ += (clampedMix - smoothMix_) * smoothCoeff_;
        smoothActive_ += (targetActive - smoothActive_) * smoothCoeff_;
        const float effectiveWet = smoothMix_ * smoothActive_;
        const float effectiveDry = 1.0f - effectiveWet;

        const float outL = dL * effectiveDry + safeL * effectiveWet;
        const float outR = dR * effectiveDry + safeR * effectiveWet;

        wetL[i] = outL;
        wetR[i] = outR;

        drySqSum += 0.5 * (static_cast<double> (dL) * dL + static_cast<double> (dR) * dR);
        outSqSum += 0.5 * (static_cast<double> (outL) * outL + static_cast<double> (outR) * outR);
    }

    if (blockFaults > 0)
        faultCount_.fetch_add (blockFaults, std::memory_order_relaxed);

    if (blockClipped)
    {
        clipHoldBlocks_ = 25;
        recentClip_.store (true, std::memory_order_relaxed);
    }
    else if (clipHoldBlocks_ > 0)
    {
        if (--clipHoldBlocks_ == 0)
            recentClip_.store (false, std::memory_order_relaxed);
    }

    const float inRms = static_cast<float> (std::sqrt (drySqSum / static_cast<double> (numSamples)));
    const float outRms = static_cast<float> (std::sqrt (outSqSum / static_cast<double> (numSamples)));
    const float inDb = linearToDb (inRms);
    const float outDb = linearToDb (outRms);
    const float grDb = std::max (0.0f, inDb - outDb);

    inputRmsDb_.store (inDb, std::memory_order_relaxed);
    outputRmsDb_.store (outDb, std::memory_order_relaxed);
    gainReductionDb_.store (grDb, std::memory_order_relaxed);

    if (frameReady_.load (std::memory_order_acquire))
        return;
    auto& dst = nextFrame_;
    dst.inputRmsDb = inDb;
    dst.outputRmsDb = outDb;
    dst.gainReductionDb = grDb;
    dst.safetyClipped = recentClip_.load (std::memory_order_relaxed);

    for (int i = 0; i < kWaveSampleCount; ++i)
    {
        const int srcIdx = (i * numSamples) / kWaveSampleCount;
        const float dL = (dryL != nullptr && std::isfinite (dryL[srcIdx])) ? dryL[srcIdx] : 0.0f;
        const float dR = (dryR != nullptr && std::isfinite (dryR[srcIdx])) ? dryR[srcIdx] : dL;
        dst.dryWave[static_cast<size_t> (i)] = 0.5f * (dL + dR);
        dst.wetWave[static_cast<size_t> (i)] = 0.5f * (wetL[srcIdx] + wetR[srcIdx]);
    }

    for (int i = 0; i < kStereoSampleCount; ++i)
    {
        const int srcIdx = (i * numSamples) / kStereoSampleCount;
        dst.stereoL[static_cast<size_t> (i)] = wetL[srcIdx];
        dst.stereoR[static_cast<size_t> (i)] = wetR[srcIdx];
    }

    // Lightweight log-spaced Goertzel-like spectral profile (48 bins) for smooth UI visualization
    const int dftN = std::min (numSamples, 128);
    for (int b = 0; b < kSpectrumBinCount; ++b)
    {
        const float normBin = static_cast<float> (b) / static_cast<float> (kSpectrumBinCount - 1);
        const float freqHz = 40.0f * std::pow (400.0f, normBin); // 40 Hz -> 16 kHz
        const float w = 2.0f * kPi * freqHz / static_cast<float> (sampleRate_);
        const float coeff = 2.0f * std::cos (w);
        float s0 = 0.0f, s1 = 0.0f, s2 = 0.0f;
        for (int n = 0; n < dftN; ++n)
        {
            const float sample = 0.5f * (wetL[n] + wetR[n]);
            s0 = sample + coeff * s1 - s2;
            s2 = s1;
            s1 = s0;
        }
        const float power = s1 * s1 + s2 * s2 - coeff * s1 * s2;
        const float mag = std::sqrt (std::max (0.0f, power)) / static_cast<float> (dftN);
        const float db = linearToDb (mag * 4.0f);
        const float normMag = std::clamp ((db + 60.0f) / 60.0f, 0.0f, 1.0f);
        dst.spectrum[static_cast<size_t> (b)] = normMag;
    }

    frameReady_.store (true, std::memory_order_release);
}

TelemetrySnapshot SafetyGuard::readTelemetry() const
{
    if (frameReady_.load (std::memory_order_acquire))
    {
        displayedFrame_ = nextFrame_;
        frameReady_.store (false, std::memory_order_release);
    }
    return displayedFrame_;
}

} // namespace eic
