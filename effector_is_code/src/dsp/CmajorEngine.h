#pragma once

#include "../model/EffectTypes.h"

#include <array>
#include <atomic>
#include <cstdint>
#include <memory>
#include <mutex>
#include <string>
#include <vector>

namespace eic
{

struct CompileReport
{
    bool ok = false;
    int compileMs = 0;
    std::string processorName;
    std::vector<ParamSpec> params;
    std::vector<CompileDiagnostic> diagnostics;
    std::string errorSummary;
};

/**
 * Thread-safe Cmajor JIT compilation and lock-free audio processing engine.
 *
 * - Compilation runs strictly off the audio thread (serialized by compileMutex_).
 * - Swapping to a newly compiled performer happens lock-free on the audio thread
 *   with a 15 ms equal-power crossfade.
 * - Retired performers are reclaimed off the audio thread.
 */
class CmajorEngine
{
public:
    CmajorEngine();
    ~CmajorEngine();

    CmajorEngine (const CmajorEngine&) = delete;
    CmajorEngine& operator= (const CmajorEngine&) = delete;

    /** Explicitly initializes CmajPerformer.dll (auto-discovered if path is empty). */
    static bool initialiseLibrary (const std::string& explicitDllPath = {});
    static std::string getLoadedLibraryPath();
    static bool isLibraryLoaded();

    /** Configures audio format; recompiles active source if sample rate changed. */
    void prepare (double sampleRate, int maxBlockSize);

    /**
     * Compiles Cmajor source off the audio thread and schedules lock-free hot-swap.
     * On compile failure, the currently running performer remains untouched.
     */
    CompileReport compileAndSwap (const std::string& cmajorCode,
                                  const UiManifest* uiHints = nullptr,
                                  const std::map<std::string, float>* overrideRealValues = nullptr);

    /** Updates a real parameter value for a slot (safe from any thread). */
    void setSlotRealValue (int slot, float realValue) noexcept;
    float getSlotRealValue (int slot) const noexcept;

    /**
     * Renders stereo audio into outL/outR using the active Cmajor performer.
     * Audio-thread safe: zero heap allocation, zero mutex blocking.
     */
    void processBlock (const float* inL,
                       const float* inR,
                       float* outL,
                       float* outR,
                       int numSamples);

    /** Reclaims retired performers (call periodically from non-audio thread). */
    void reclaimRetired();

    std::vector<ParamSpec> getActiveParams() const;
    std::string getActiveSource() const;
    double getSampleRate() const noexcept { return sampleRate_.load (std::memory_order_relaxed); }

private:
    struct CompiledProgram;

    void pushRetired (CompiledProgram* prog) noexcept;
    void renderSingle (CompiledProgram& prog,
                       const float* inL,
                       const float* inR,
                       float* outL,
                       float* outR,
                       int numSamples,
                       bool forceAllParams);

    std::atomic<double> sampleRate_ { 48000.0 };
    std::atomic<int> maxBlockSize_ { 1024 };

    mutable std::mutex compileMutex_;
    std::string activeSource_;
    UiManifest lastUiHints_;
    std::vector<ParamSpec> activeParams_;

    // Lock-free pending handoff from compile thread -> audio thread
    std::atomic<CompiledProgram*> pending_ { nullptr };

    // Audio-thread owned active and crossfading outgoing programs
    CompiledProgram* active_ = nullptr;
    CompiledProgram* outgoing_ = nullptr;
    int crossfadePos_ = 0;
    int crossfadeTotal_ = 720; // 15 ms @ 48 kHz

    // Pre-allocated scratch buffers for crossfading (resized only in prepare())
    std::vector<float> fadeScratchL_;
    std::vector<float> fadeScratchR_;

    // Lock-free retired ring buffer (audio thread pushes, compile/UI thread deletes)
    static constexpr size_t kRetiredRingSize = 32;
    std::array<std::atomic<CompiledProgram*>, kRetiredRingSize> retiredRing_ {};

    // Per-slot parameter values and dirty flags read by audio thread
    std::array<std::atomic<float>, kMaxParamSlots> slotRealValues_ {};
    std::array<std::atomic<uint32_t>, kMaxParamSlots> slotVersions_ {};
    std::array<uint32_t, kMaxParamSlots> audioSeenVersions_ {};
};

} // namespace eic
