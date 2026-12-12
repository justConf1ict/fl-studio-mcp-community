#include "CmajorEngine.h"

#ifndef CMAJOR_DLL
 #define CMAJOR_DLL 1
#endif

#include <cmajor/API/cmaj_Engine.h>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <filesystem>
#include <sstream>

#ifdef _WIN32
 #ifndef NOMINMAX
  #define NOMINMAX
 #endif
 #include <windows.h>
#endif

namespace eic
{

namespace
{
std::mutex gLibraryMutex;
bool gLibraryInitialised = false;
std::string gLoadedDllPath;

std::filesystem::path getCurrentModuleDir()
{
#ifdef _WIN32
    HMODULE hm = nullptr;
    if (GetModuleHandleExW (GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS |
                            GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                            reinterpret_cast<LPCWSTR> (&getCurrentModuleDir),
                            &hm))
    {
        wchar_t pathBuf[MAX_PATH * 4] = {};
        DWORD len = GetModuleFileNameW (hm, pathBuf, static_cast<DWORD> (std::size (pathBuf)));
        if (len > 0)
            return std::filesystem::path (pathBuf).parent_path();
    }
#endif
    return std::filesystem::current_path();
}

std::vector<std::filesystem::path> candidateDllPaths (const std::string& explicitPath)
{
    std::vector<std::filesystem::path> list;
    if (! explicitPath.empty())
        list.emplace_back (explicitPath);

    if (const char* envPath = std::getenv ("EFFECTOR_CMAJOR_DLL"))
    {
        if (envPath[0] != '\0')
            list.emplace_back (envPath);
    }

    const auto modDir = getCurrentModuleDir();
    list.push_back (modDir / "CmajPerformer.dll");
    list.push_back (modDir.parent_path() / "CmajPerformer.dll");
    list.push_back (modDir.parent_path().parent_path() / "CmajPerformer.dll");
    list.push_back (std::filesystem::current_path() / "effector_is_code" / "third_party" / "cmajor_bin" / "CmajPerformer.dll");
    list.push_back (std::filesystem::current_path() / "third_party" / "cmajor_bin" / "CmajPerformer.dll");
    list.push_back ("C:/Program Files/Cmajor/CmajPerformer.dll");
    return list;
}

double annotationNumber (const choc::value::ValueView& ann, const char* key, double fallback)
{
    if (! ann.isObject() || ! ann.hasObjectMember (key))
        return fallback;
    const auto v = ann[key];
    if (v.isFloat()) return v.get<double>();
    if (v.isInt()) return static_cast<double> (v.get<int64_t>());
    if (v.isBool()) return v.get<bool>() ? 1.0 : 0.0;
    return fallback;
}

std::string annotationString (const choc::value::ValueView& ann, const char* key, const std::string& fallback = {})
{
    if (! ann.isObject() || ! ann.hasObjectMember (key))
        return fallback;
    const auto v = ann[key];
    if (v.isString())
        return std::string (v.getString());
    return fallback;
}

bool annotationBool (const choc::value::ValueView& ann, const char* key, bool fallback = false)
{
    if (! ann.isObject() || ! ann.hasObjectMember (key))
        return fallback;
    const auto v = ann[key];
    if (v.isBool()) return v.get<bool>();
    if (v.isInt()) return v.get<int64_t>() != 0;
    return fallback;
}

std::vector<std::string> splitOptions (const std::string& text)
{
    std::vector<std::string> out;
    if (text.empty())
        return out;
    std::stringstream ss (text);
    std::string item;
    while (std::getline (ss, item, '|'))
    {
        while (! item.empty() && item.front() == ' ') item.erase (item.begin());
        while (! item.empty() && item.back() == ' ') item.pop_back();
        if (! item.empty())
            out.push_back (item);
    }
    return out;
}

} // namespace

struct CmajorEngine::CompiledProgram
{
    struct ParamBinding
    {
        ParamSpec spec;
        cmaj::EndpointHandle handle {};
        enum class ValueKind { float32, float64, int32, boolean } kind = ValueKind::float32;
    };

    cmaj::Engine engine;
    cmaj::Performer performer;

    cmaj::EndpointHandle audioInHandle {};
    cmaj::EndpointHandle audioOutHandle {};
    uint32_t audioInChannels = 0;
    uint32_t audioOutChannels = 0;
    uint32_t maxBlock = 1024;

    std::vector<ParamBinding> params;
    std::vector<float> interleavedIn;
    std::vector<float> interleavedOut;
    bool initializedParams = false;
};

CmajorEngine::CmajorEngine()
{
    for (auto& slot : retiredRing_)
        slot.store (nullptr, std::memory_order_relaxed);
    for (int i = 0; i < kMaxParamSlots; ++i)
    {
        slotRealValues_[static_cast<size_t> (i)].store (0.0f, std::memory_order_relaxed);
        slotVersions_[static_cast<size_t> (i)].store (0, std::memory_order_relaxed);
        audioSeenVersions_[static_cast<size_t> (i)] = 0;
    }
    fadeScratchL_.assign (2048, 0.0f);
    fadeScratchR_.assign (2048, 0.0f);
}

CmajorEngine::~CmajorEngine()
{
    if (auto* p = pending_.exchange (nullptr, std::memory_order_acq_rel))
        delete p;
    delete active_;
    active_ = nullptr;
    delete outgoing_;
    outgoing_ = nullptr;
    reclaimRetired();
}

bool CmajorEngine::initialiseLibrary (const std::string& explicitDllPath)
{
    std::lock_guard<std::mutex> lock (gLibraryMutex);
    if (gLibraryInitialised)
        return true;

    for (const auto& candidate : candidateDllPaths (explicitDllPath))
    {
        std::error_code ec;
        if (std::filesystem::exists (candidate, ec))
        {
            const auto utf8Path = candidate.u8string();
            const std::string pathStr (reinterpret_cast<const char*> (utf8Path.data()), utf8Path.size());
            if (cmaj::Library::initialise (pathStr))
            {
                gLibraryInitialised = true;
                gLoadedDllPath = pathStr;
                return true;
            }
        }
    }
    return false;
}

std::string CmajorEngine::getLoadedLibraryPath()
{
    std::lock_guard<std::mutex> lock (gLibraryMutex);
    return gLoadedDllPath;
}

bool CmajorEngine::isLibraryLoaded()
{
    std::lock_guard<std::mutex> lock (gLibraryMutex);
    return gLibraryInitialised;
}

void CmajorEngine::prepare (double sampleRate, int maxBlockSize)
{
    const double safeRate = sampleRate > 1000.0 ? sampleRate : 48000.0;
    const int safeBlock = std::max (256, std::min (maxBlockSize, 8192));
    const double prevRate = sampleRate_.exchange (safeRate, std::memory_order_relaxed);
    maxBlockSize_.store (safeBlock, std::memory_order_relaxed);

    crossfadeTotal_ = std::max (64, static_cast<int> (safeRate * 0.015));
    if (static_cast<int> (fadeScratchL_.size()) < crossfadeTotal_)
    {
        fadeScratchL_.assign (static_cast<size_t> (crossfadeTotal_), 0.0f);
        fadeScratchR_.assign (static_cast<size_t> (crossfadeTotal_), 0.0f);
    }

    // Recompile active source if sample rate actually changed and a patch is already loaded
    std::string sourceCopy;
    UiManifest hintsCopy;
    std::map<std::string, float> currentVals;
    {
        std::lock_guard<std::mutex> lock (compileMutex_);
        if (! activeSource_.empty() && std::fabs (prevRate - safeRate) > 1.0)
        {
            sourceCopy = activeSource_;
            hintsCopy = lastUiHints_;
            for (const auto& p : activeParams_)
                currentVals[p.id] = getSlotRealValue (p.slot);
        }
    }
    if (! sourceCopy.empty())
        compileAndSwap (sourceCopy, &hintsCopy, &currentVals);
}

CompileReport CmajorEngine::compileAndSwap (const std::string& cmajorCode,
                                            const UiManifest* uiHints,
                                            const std::map<std::string, float>* overrideRealValues)
{
    CompileReport report;
    const auto t0 = std::chrono::steady_clock::now();

    reclaimRetired();

    if (! initialiseLibrary())
    {
        report.ok = false;
        report.errorSummary = "CmajPerformer.dll could not be located or loaded.";
        report.diagnostics.push_back ({ 0, 0, report.errorSummary });
        return report;
    }

    std::lock_guard<std::mutex> lock (compileMutex_);

    cmaj::DiagnosticMessageList messages;
    cmaj::Program program;
    if (! program.parse (messages, "effect.cmajor", cmajorCode) || messages.hasErrors())
    {
        for (const auto& msg : messages.messages)
        {
            report.diagnostics.push_back ({
                static_cast<int> (msg.location.lineAndColumn.line),
                static_cast<int> (msg.location.lineAndColumn.column),
                msg.description
            });
        }
        report.errorSummary = messages.toString();
        return report;
    }

    auto engine = cmaj::Engine::create();
    if (! engine)
    {
        report.errorSummary = "Failed to create Cmajor JIT engine.";
        report.diagnostics.push_back ({ 0, 0, report.errorSummary });
        return report;
    }

    const double rate = sampleRate_.load (std::memory_order_relaxed);
    const uint32_t block = static_cast<uint32_t> (std::max (1024, maxBlockSize_.load (std::memory_order_relaxed)));

    cmaj::BuildSettings settings;
    settings.setFrequency (rate)
            .setMaxBlockSize (block)
            .setEventBufferSize (256)
            .setOptimisationLevel (2);
    engine.setBuildSettings (settings);

    if (! engine.load (messages, program, nullptr, nullptr) || messages.hasErrors())
    {
        for (const auto& msg : messages.messages)
        {
            report.diagnostics.push_back ({
                static_cast<int> (msg.location.lineAndColumn.line),
                static_cast<int> (msg.location.lineAndColumn.column),
                msg.description
            });
        }
        report.errorSummary = messages.toString();
        return report;
    }

    auto compiled = std::make_unique<CompiledProgram>();
    compiled->maxBlock = block;

    const auto inputs = engine.getInputEndpoints();
    const auto outputs = engine.getOutputEndpoints();

    // Find audio input stream
    for (const auto& ep : inputs.endpoints)
    {
        if (ep.isStream() && ep.getNumAudioChannels() > 0 && compiled->audioInChannels == 0)
        {
            compiled->audioInHandle = engine.getEndpointHandle (ep.endpointID);
            compiled->audioInChannels = ep.getNumAudioChannels();
        }
    }

    // Find audio output stream
    for (const auto& ep : outputs.endpoints)
    {
        if (ep.isStream() && ep.getNumAudioChannels() > 0 && compiled->audioOutChannels == 0)
        {
            compiled->audioOutHandle = engine.getEndpointHandle (ep.endpointID);
            compiled->audioOutChannels = ep.getNumAudioChannels();
        }
    }

    if (compiled->audioOutChannels == 0)
    {
        report.errorSummary = "Cmajor processor must expose an output audio stream (e.g. 'output stream float<2> out;').";
        report.diagnostics.push_back ({ 1, 1, report.errorSummary });
        return report;
    }

    // Extract parameter endpoints (up to kMaxParamSlots)
    int nextSlot = 0;
    for (const auto& ep : inputs.endpoints)
    {
        if (nextSlot >= kMaxParamSlots)
            break;
        if (! (ep.isEvent() || ep.isValue()))
            continue;
        if (ep.dataTypes.empty())
            continue;

        const auto& dt = ep.dataTypes.front();
        if (! (dt.isFloat() || dt.isInt() || dt.isBool()))
            continue;
        if (ep.isMIDI() || ep.isTimeline())
            continue;

        CompiledProgram::ParamBinding binding;
        binding.handle = engine.getEndpointHandle (ep.endpointID);

        if (dt.isFloat64()) binding.kind = CompiledProgram::ParamBinding::ValueKind::float64;
        else if (dt.isFloat()) binding.kind = CompiledProgram::ParamBinding::ValueKind::float32;
        else if (dt.isBool()) binding.kind = CompiledProgram::ParamBinding::ValueKind::boolean;
        else binding.kind = CompiledProgram::ParamBinding::ValueKind::int32;

        ParamSpec spec;
        spec.slot = nextSlot;
        spec.id = ep.endpointID.toString();
        spec.isEvent = ep.isEvent();

        const auto ann = ep.annotation.getView();
        spec.name = annotationString (ann, "name", spec.id);
        spec.unit = annotationString (ann, "unit", {});
        spec.group = annotationString (ann, "group", "Controls");
        spec.options = splitOptions (annotationString (ann, "text", {}));

        const bool isBool = dt.isBool() || annotationBool (ann, "boolean", false);
        if (isBool)
        {
            spec.minVal = 0.0f;
            spec.maxVal = 1.0f;
            spec.step = 1.0f;
            spec.defaultVal = static_cast<float> (annotationNumber (ann, "init", 0.0));
            spec.widget = "toggle";
            if (spec.options.empty())
                spec.options = { "Off", "On" };
        }
        else if (! spec.options.empty())
        {
            spec.minVal = static_cast<float> (annotationNumber (ann, "min", 0.0));
            spec.maxVal = static_cast<float> (annotationNumber (ann, "max", static_cast<double> (spec.options.size() - 1)));
            spec.step = static_cast<float> (annotationNumber (ann, "step", 1.0));
            spec.defaultVal = static_cast<float> (annotationNumber (ann, "init", spec.minVal));
            spec.widget = spec.options.size() <= 5 ? "segmented" : "knob";
        }
        else
        {
            spec.minVal = static_cast<float> (annotationNumber (ann, "min", 0.0));
            spec.maxVal = static_cast<float> (annotationNumber (ann, "max", 1.0));
            if (spec.maxVal <= spec.minVal)
                spec.maxVal = spec.minVal + 1.0f;
            spec.step = static_cast<float> (annotationNumber (ann, "step", 0.0));
            spec.defaultVal = static_cast<float> (annotationNumber (ann, "init", spec.minVal));
            spec.defaultVal = std::clamp (spec.defaultVal, spec.minVal, spec.maxVal);
            spec.widget = "knob";
        }

        if (uiHints != nullptr)
        {
            auto it = uiHints->groups.find (spec.id);
            if (it != uiHints->groups.end() && ! it->second.empty())
                spec.group = it->second;
        }

        binding.spec = spec;
        compiled->params.push_back (binding);
        report.params.push_back (spec);
        ++nextSlot;
    }

    if (! engine.link (messages) || messages.hasErrors())
    {
        for (const auto& msg : messages.messages)
        {
            report.diagnostics.push_back ({
                static_cast<int> (msg.location.lineAndColumn.line),
                static_cast<int> (msg.location.lineAndColumn.column),
                msg.description
            });
        }
        report.errorSummary = messages.toString();
        return report;
    }

    auto performer = engine.createPerformer();
    if (! performer)
    {
        report.errorSummary = "Cmajor linked successfully but failed to instantiate Performer.";
        report.diagnostics.push_back ({ 0, 0, report.errorSummary });
        return report;
    }

    // Grab processor name from program details if available
    const auto details = engine.getProgramDetails();
    if (details.isObject() && details.hasObjectMember ("mainProcessor"))
    {
        const auto mp = details["mainProcessor"];
        if (mp.isString())
            report.processorName = std::string (mp.getString());
    }

    compiled->engine = std::move (engine);
    compiled->performer = std::move (performer);
    compiled->interleavedIn.assign (static_cast<size_t> (block) * std::max (1u, compiled->audioInChannels), 0.0f);
    compiled->interleavedOut.assign (static_cast<size_t> (block) * std::max (1u, compiled->audioOutChannels), 0.0f);

    // Seed slot values before handoff
    for (const auto& p : report.params)
    {
        float initVal = p.defaultVal;
        if (overrideRealValues != nullptr)
        {
            auto it = overrideRealValues->find (p.id);
            if (it != overrideRealValues->end())
                initVal = std::clamp (it->second, p.minVal, p.maxVal);
        }
        setSlotRealValue (p.slot, initVal);
    }

    activeSource_ = cmajorCode;
    activeParams_ = report.params;
    if (uiHints != nullptr)
        lastUiHints_ = *uiHints;

    // Publish lock-free to audio thread
    auto* rawNew = compiled.release();
    if (auto* unconsumed = pending_.exchange (rawNew, std::memory_order_acq_rel))
        delete unconsumed;

    const auto t1 = std::chrono::steady_clock::now();
    report.compileMs = static_cast<int> (std::chrono::duration_cast<std::chrono::milliseconds> (t1 - t0).count());
    report.ok = true;
    return report;
}

void CmajorEngine::setSlotRealValue (int slot, float realValue) noexcept
{
    if (slot < 0 || slot >= kMaxParamSlots)
        return;
    slotRealValues_[static_cast<size_t> (slot)].store (realValue, std::memory_order_relaxed);
    slotVersions_[static_cast<size_t> (slot)].fetch_add (1, std::memory_order_release);
}

float CmajorEngine::getSlotRealValue (int slot) const noexcept
{
    if (slot < 0 || slot >= kMaxParamSlots)
        return 0.0f;
    return slotRealValues_[static_cast<size_t> (slot)].load (std::memory_order_relaxed);
}

void CmajorEngine::pushRetired (CompiledProgram* prog) noexcept
{
    if (prog == nullptr)
        return;
    for (auto& slot : retiredRing_)
    {
        CompiledProgram* expected = nullptr;
        if (slot.compare_exchange_strong (expected, prog, std::memory_order_acq_rel))
            return;
    }
    // Ring full (extremely unlikely): drop cleanly off-path is not possible here,
    // leave last slot overwritten only after caller drains.
}

void CmajorEngine::reclaimRetired()
{
    for (auto& slot : retiredRing_)
    {
        if (auto* p = slot.exchange (nullptr, std::memory_order_acq_rel))
            delete p;
    }
}

void CmajorEngine::renderSingle (CompiledProgram& prog,
                                 const float* inL,
                                 const float* inR,
                                 float* outL,
                                 float* outR,
                                 int numSamples,
                                 bool forceAllParams)
{
    // Push any changed parameter events / values
    for (const auto& b : prog.params)
    {
        // The previous patch must keep its values while the new patch takes over its slots.
        if (&prog == outgoing_)
            break;
        const size_t idx = static_cast<size_t> (b.spec.slot);
        const uint32_t ver = slotVersions_[idx].load (std::memory_order_acquire);
        if (forceAllParams || ver != audioSeenVersions_[idx])
        {
            const float val = slotRealValues_[idx].load (std::memory_order_relaxed);
            audioSeenVersions_[idx] = ver;

            if (b.spec.isEvent)
            {
                switch (b.kind)
                {
                    case CompiledProgram::ParamBinding::ValueKind::float32:
                        prog.performer.addInputEvent (b.handle, 0, val);
                        break;
                    case CompiledProgram::ParamBinding::ValueKind::float64:
                        prog.performer.addInputEvent (b.handle, 0, static_cast<double> (val));
                        break;
                    case CompiledProgram::ParamBinding::ValueKind::int32:
                        prog.performer.addInputEvent (b.handle, 0, static_cast<int32_t> (std::lround (val)));
                        break;
                    case CompiledProgram::ParamBinding::ValueKind::boolean:
                        prog.performer.addInputEvent (b.handle, 0, val >= 0.5f);
                        break;
                }
            }
            else
            {
                switch (b.kind)
                {
                    case CompiledProgram::ParamBinding::ValueKind::float32:
                        prog.performer.setInputValue (b.handle, val, 0);
                        break;
                    case CompiledProgram::ParamBinding::ValueKind::float64:
                        prog.performer.setInputValue (b.handle, static_cast<double> (val), 0);
                        break;
                    case CompiledProgram::ParamBinding::ValueKind::int32:
                        prog.performer.setInputValue (b.handle, static_cast<int32_t> (std::lround (val)), 0);
                        break;
                    case CompiledProgram::ParamBinding::ValueKind::boolean:
                        prog.performer.setInputValue (b.handle, val >= 0.5f, 0);
                        break;
                }
            }
        }
    }

    int offset = 0;
    const int chunkCap = static_cast<int> (prog.maxBlock);

    while (offset < numSamples)
    {
        const int n = std::min (numSamples - offset, chunkCap);
        prog.performer.setBlockSize (static_cast<uint32_t> (n));

        if (prog.audioInChannels > 0)
        {
            if (prog.audioInChannels == 1)
            {
                for (int i = 0; i < n; ++i)
                {
                    const float l = inL != nullptr ? inL[offset + i] : 0.0f;
                    const float r = inR != nullptr ? inR[offset + i] : l;
                    prog.interleavedIn[static_cast<size_t> (i)] = 0.5f * (l + r);
                }
            }
            else
            {
                const uint32_t ch = prog.audioInChannels;
                for (int i = 0; i < n; ++i)
                {
                    const float l = inL != nullptr ? inL[offset + i] : 0.0f;
                    const float r = inR != nullptr ? inR[offset + i] : l;
                    const size_t base = static_cast<size_t> (i) * ch;
                    prog.interleavedIn[base] = l;
                    prog.interleavedIn[base + 1] = r;
                    for (uint32_t c = 2; c < ch; ++c)
                        prog.interleavedIn[base + c] = 0.0f;
                }
            }
            prog.performer.setInputFrames (prog.audioInHandle,
                                           prog.interleavedIn.data(),
                                           static_cast<uint32_t> (n));
        }

        prog.performer.advance();

        prog.performer.copyOutputFrames (prog.audioOutHandle,
                                         prog.interleavedOut.data(),
                                         static_cast<uint32_t> (n));

        if (prog.audioOutChannels == 1)
        {
            for (int i = 0; i < n; ++i)
            {
                const float s = prog.interleavedOut[static_cast<size_t> (i)];
                outL[offset + i] = s;
                outR[offset + i] = s;
            }
        }
        else
        {
            const uint32_t ch = prog.audioOutChannels;
            for (int i = 0; i < n; ++i)
            {
                const size_t base = static_cast<size_t> (i) * ch;
                outL[offset + i] = prog.interleavedOut[base];
                outR[offset + i] = prog.interleavedOut[base + 1];
            }
        }

        offset += n;
    }
}

void CmajorEngine::processBlock (const float* inL,
                                 const float* inR,
                                 float* outL,
                                 float* outR,
                                 int numSamples)
{
    if (numSamples <= 0)
        return;

    // Check lock-free handoff for a freshly compiled program
    if (auto* incoming = pending_.exchange (nullptr, std::memory_order_acq_rel))
    {
        if (outgoing_ != nullptr)
            pushRetired (outgoing_);

        outgoing_ = active_;
        active_ = incoming;
        crossfadePos_ = 0;

    }

    if (active_ == nullptr)
    {
        for (int i = 0; i < numSamples; ++i)
        {
            outL[i] = inL != nullptr ? inL[i] : 0.0f;
            outR[i] = inR != nullptr ? inR[i] : outL[i];
        }
        return;
    }

    const bool firstBlockForActive = ! active_->initializedParams;
    renderSingle (*active_, inL, inR, outL, outR, numSamples, firstBlockForActive);
    active_->initializedParams = true;

    if (outgoing_ != nullptr)
    {
        const int fadeCount = std::min (numSamples, crossfadeTotal_ - crossfadePos_);
        renderSingle (*outgoing_, inL, inR, fadeScratchL_.data(), fadeScratchR_.data(), fadeCount, false);

        for (int i = 0; i < fadeCount; ++i)
        {
            // Complementary smoothstep gains keep correlated patches at unity.
            const float t = static_cast<float> (crossfadePos_++) / static_cast<float> (crossfadeTotal_);
            const float gainIn = t * t * (3.0f - 2.0f * t);
            const float gainOut = 1.0f - gainIn;
            outL[i] = outL[i] * gainIn + fadeScratchL_[static_cast<size_t> (i)] * gainOut;
            outR[i] = outR[i] * gainIn + fadeScratchR_[static_cast<size_t> (i)] * gainOut;
        }

        if (crossfadePos_ >= crossfadeTotal_)
        {
            pushRetired (outgoing_);
            outgoing_ = nullptr;
        }
    }
}

std::vector<ParamSpec> CmajorEngine::getActiveParams() const
{
    std::lock_guard<std::mutex> lock (compileMutex_);
    return activeParams_;
}

std::string CmajorEngine::getActiveSource() const
{
    std::lock_guard<std::mutex> lock (compileMutex_);
    return activeSource_;
}

} // namespace eic
