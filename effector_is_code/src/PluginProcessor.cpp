#include "PluginProcessor.h"
#include "PluginEditor.h"
#include "presets/StarterPatches.h"

#include <algorithm>
#include <cctype>
#include <cmath>
#include <iomanip>
#include <sstream>

namespace eic
{

namespace
{
std::string toLowerCopy (std::string s)
{
    std::transform (s.begin(), s.end(), s.begin(), [] (unsigned char c)
    {
        return static_cast<char> (std::tolower (c));
    });
    return s;
}

std::string formatRealValueText (const ParamSpec& spec, float realVal)
{
    if (! spec.options.empty())
    {
        const int idx = std::clamp (static_cast<int> (std::lround (realVal - spec.minVal)),
                                    0,
                                    static_cast<int> (spec.options.size()) - 1);
        return spec.options[static_cast<size_t> (idx)];
    }

    std::ostringstream oss;
    const auto unitLower = toLowerCopy (spec.unit);
    if (unitLower == "hz")
    {
        if (std::fabs (realVal) >= 1000.0f)
            oss << std::fixed << std::setprecision (2) << (realVal / 1000.0f) << " kHz";
        else
            oss << static_cast<int> (std::lround (realVal)) << " Hz";
    }
    else if (spec.unit == "dB")
    {
        oss << std::fixed << std::setprecision (1) << (realVal > 0.05f ? "+" : "") << realVal << " dB";
    }
    else if (spec.unit == "%")
    {
        oss << static_cast<int> (std::lround (realVal)) << "%";
    }
    else if (spec.step >= 1.0f)
    {
        oss << static_cast<int> (std::lround (realVal));
        if (! spec.unit.empty())
            oss << " " << spec.unit;
    }
    else
    {
        const int prec = (spec.maxVal - spec.minVal) <= 4.0f ? 2 : 1;
        oss << std::fixed << std::setprecision (prec) << realVal;
        if (! spec.unit.empty())
            oss << " " << spec.unit;
    }
    return oss.str();
}
} // namespace

//==============================================================================
DynamicSlotParameter::DynamicSlotParameter (int slotIndex, std::function<void (int, float)> onChanged)
    : juce::AudioProcessorParameterWithID (
          juce::ParameterID { "slot_" + juce::String (slotIndex).paddedLeft ('0', 2), 1 },
          "Slot " + juce::String (slotIndex + 1)),
      slotIndex_ (slotIndex),
      onChanged_ (std::move (onChanged))
{
    spec_.slot = slotIndex;
    spec_.id = "slot_" + std::to_string (slotIndex);
    spec_.name = "Slot " + std::to_string (slotIndex + 1);
}

void DynamicSlotParameter::updateSpec (const ParamSpec& spec, bool hasActiveSpec)
{
    {
        std::lock_guard<std::mutex> lock (specMutex_);
        spec_ = spec;
    }
    active_.store (hasActiveSpec, std::memory_order_relaxed);
}

ParamSpec DynamicSlotParameter::getSpec() const
{
    std::lock_guard<std::mutex> lock (specMutex_);
    return spec_;
}

void DynamicSlotParameter::setValue (float newValue)
{
    const float clamped = std::clamp (newValue, 0.0f, 1.0f);
    normalized_.store (clamped, std::memory_order_relaxed);
    if (onChanged_)
        onChanged_ (slotIndex_, clamped);
}

float DynamicSlotParameter::getDefaultValue() const
{
    std::lock_guard<std::mutex> lock (specMutex_);
    return spec_.realToNormalized (spec_.defaultVal);
}

juce::String DynamicSlotParameter::getName (int maximumStringLength) const
{
    std::lock_guard<std::mutex> lock (specMutex_);
    const std::string label = active_.load (std::memory_order_relaxed)
                                  ? spec_.name
                                  : ("Slot " + std::to_string (slotIndex_ + 1));
    return juce::String (label).substring (0, maximumStringLength);
}

juce::String DynamicSlotParameter::getLabel() const
{
    std::lock_guard<std::mutex> lock (specMutex_);
    return active_.load (std::memory_order_relaxed) ? juce::String (spec_.unit) : juce::String();
}

juce::String DynamicSlotParameter::getText (float normalizedValue, int maximumStringLength) const
{
    std::lock_guard<std::mutex> lock (specMutex_);
    if (! active_.load (std::memory_order_relaxed))
        return juce::String (normalizedValue, 2).substring (0, maximumStringLength);
    const float realVal = spec_.normalizedToReal (normalizedValue);
    return juce::String (formatRealValueText (spec_, realVal)).substring (0, maximumStringLength);
}

float DynamicSlotParameter::getValueForText (const juce::String& text) const
{
    std::lock_guard<std::mutex> lock (specMutex_);
    if (! active_.load (std::memory_order_relaxed))
        return std::clamp (text.getFloatValue(), 0.0f, 1.0f);
    return spec_.realToNormalized (text.getFloatValue());
}

//==============================================================================
EffectorProcessor::EffectorProcessor()
    : AudioProcessor (BusesProperties()
                          .withInput ("Input", juce::AudioChannelSet::stereo(), true)
                          .withOutput ("Output", juce::AudioChannelSet::stereo(), true)),
      instanceId_ (InstanceServer::generateUuid()),
      uiManifest_ (getStarterUiManifest()),
      currentSource_ (getStarterCmajorCode())
{
    mixParam_ = new juce::AudioParameterFloat (
        juce::ParameterID { "mix", 1 },
        "Mix",
        juce::NormalisableRange<float> (0.0f, 1.0f, 0.001f),
        1.0f);
    addParameter (mixParam_);

    bypassParam_ = new juce::AudioParameterBool (
        juce::ParameterID { "bypass", 1 },
        "Bypass",
        false);
    addParameter (bypassParam_);

    for (int i = 0; i < kMaxParamSlots; ++i)
    {
        auto* slot = new DynamicSlotParameter (i, [this] (int idx, float norm)
        {
            syncDynamicSlotToEngine (idx, norm);
        });
        slotParams_[static_cast<size_t> (i)] = slot;
        addParameter (slot);
    }

    safetyGuard_.prepare (48000.0);
    cmajorEngine_.prepare (48000.0, 1024);

    // Compile clean starter patch right away
    {
        nlohmann::json initDeploy {
            { "cmajor_code", currentSource_ },
            { "ui_manifest", uiManifest_.toJson() }
        };
        handleDeployJson (initDeploy);
    }

    InstanceHandlers handlers;
    handlers.onGetState = [this] (bool summary) { return buildStateJson (summary); };
    handlers.onDeploy = [this] (const nlohmann::json& body) { return handleDeployJson (body); };
    handlers.onSetParams = [this] (const nlohmann::json& body) { return handleSetParamsJson (body); };
    handlers.onSetLabel = [this] (const nlohmann::json& body) { return handleSetLabelJson (body); };

    ipcServer_ = std::make_unique<InstanceServer> (instanceId_, std::move (handlers));
    if (ipcServer_->start())
        publishDiscoveryNow();

    constructed_.store (true, std::memory_order_release);
    startTimer (2000);
}

EffectorProcessor::~EffectorProcessor()
{
    stopTimer();
    uiCompilePool_.removeAllJobs (true, 3000);
    if (ipcServer_)
        ipcServer_->stop();
}

void EffectorProcessor::prepareToPlay (double sampleRate, int samplesPerBlock)
{
    safetyGuard_.prepare (sampleRate);
    cmajorEngine_.prepare (sampleRate, samplesPerBlock);
    dryCopyBuffer_.setSize (2, std::max (256, samplesPerBlock), false, true, true);
}

void EffectorProcessor::releaseResources()
{
    cmajorEngine_.reclaimRetired();
}

bool EffectorProcessor::isBusesLayoutSupported (const BusesLayout& layouts) const
{
    const auto outSet = layouts.getMainOutputChannelSet();
    const auto inSet = layouts.getMainInputChannelSet();
    if (outSet != juce::AudioChannelSet::mono() && outSet != juce::AudioChannelSet::stereo())
        return false;
    return inSet == outSet;
}

void EffectorProcessor::processBlock (juce::AudioBuffer<float>& buffer, juce::MidiBuffer&)
{
    juce::ScopedNoDenormals noDenormals;

    const int numSamples = buffer.getNumSamples();
    const int numChannels = buffer.getNumChannels();
    if (numSamples <= 0 || numChannels <= 0)
        return;

    if (dryCopyBuffer_.getNumSamples() < numSamples)
        dryCopyBuffer_.setSize (2, numSamples, false, false, true);

    const float* inL = buffer.getReadPointer (0);
    const float* inR = numChannels > 1 ? buffer.getReadPointer (1) : inL;

    dryCopyBuffer_.copyFrom (0, 0, inL, numSamples);
    dryCopyBuffer_.copyFrom (1, 0, inR, numSamples);

    const float* dryL = dryCopyBuffer_.getReadPointer (0);
    const float* dryR = dryCopyBuffer_.getReadPointer (1);

    float* outL = buffer.getWritePointer (0);
    float* outR = numChannels > 1 ? buffer.getWritePointer (1) : dryCopyBuffer_.getWritePointer (1);

    cmajorEngine_.processBlock (dryL, dryR, outL, outR, numSamples);

    const float mix = mixParam_ != nullptr ? mixParam_->get() : 1.0f;
    const bool bypass = bypassParam_ != nullptr ? bypassParam_->get() : false;
    safetyGuard_.processBlock (dryL, dryR, outL, outR, numSamples, mix, bypass);
}

juce::AudioProcessorEditor* EffectorProcessor::createEditor()
{
    return new EffectorEditor (*this);
}

void EffectorProcessor::updateTrackProperties (const TrackProperties& properties)
{
    if (properties.name.has_value() && properties.name->isNotEmpty())
    {
        bool changed = false;
        {
            std::lock_guard<std::mutex> lock (stateMutex_);
            const std::string hostTrack = properties.name->toStdString();
            if (trackName_ != hostTrack)
            {
                trackName_ = hostTrack;
                if (label_.empty() || label_ == "Mixer Track")
                    label_ = hostTrack;
                changed = true;
            }
        }
        if (changed)
        {
            publishDiscoveryNow();
            bumpUiRevision();
        }
    }
}

void EffectorProcessor::getStateInformation (juce::MemoryBlock& destData)
{
    nlohmann::json state;
    {
        std::lock_guard<std::mutex> lock (stateMutex_);
        nlohmann::json paramVals = nlohmann::json::object();
        for (const auto& p : activeParams_)
            paramVals[p.id] = cmajorEngine_.getSlotRealValue (p.slot);

        state = {
            { "version", 1 },
            { "label", label_ },
            { "track_name", trackName_ },
            { "cmajor_code", currentSource_ },
            { "ui_manifest", uiManifest_.toJson() },
            { "mix", mixParam_ != nullptr ? mixParam_->get() : 1.0f },
            { "bypass", bypassParam_ != nullptr ? bypassParam_->get() : false },
            { "param_values", paramVals }
        };
    }

    const std::string dumped = state.dump();
    destData.replaceAll (dumped.data(), dumped.size());
}

void EffectorProcessor::setStateInformation (const void* data, int sizeInBytes)
{
    if (data == nullptr || sizeInBytes <= 0)
        return;

    try
    {
        const std::string raw (static_cast<const char*> (data), static_cast<size_t> (sizeInBytes));
        const auto state = nlohmann::json::parse (raw);
        if (! state.is_object())
            return;

        if (state.contains ("cmajor_code"))
        {
            if (! handleDeployJson (state).value ("ok", false))
                return;
        }
        else if (state.contains ("mix") && state["mix"].is_number() && mixParam_ != nullptr)
        {
            mixParam_->setValueNotifyingHost (std::clamp (state["mix"].get<float>(), 0.0f, 1.0f));
        }
        if (state.contains ("bypass") && state["bypass"].is_boolean() && bypassParam_ != nullptr)
            bypassParam_->setValueNotifyingHost (state["bypass"].get<bool>() ? 1.0f : 0.0f);
    }
    catch (const std::exception&)
    {
        // Ignore malformed legacy chunks safely
    }
}

void EffectorProcessor::syncDynamicSlotToEngine (int slot, float normalized)
{
    if (slot < 0 || slot >= kMaxParamSlots)
        return;
    auto* param = slotParams_[static_cast<size_t> (slot)];
    if (param == nullptr || ! param->isActive())
        return;
    const auto spec = param->getSpec();
    const float realVal = spec.normalizedToReal (normalized);
    cmajorEngine_.setSlotRealValue (slot, realVal);
    bumpUiRevision();
}

nlohmann::json EffectorProcessor::buildStateJson (bool summary) const
{
    std::lock_guard<std::mutex> lock (stateMutex_);

    nlohmann::json state {
        { "ok", true },
        { "instance_id", instanceId_ },
        { "label", label_ },
        { "track_name", trackName_ },
        { "effect_name", uiManifest_.effectName },
        { "subtitle", uiManifest_.subtitle },
        { "theme", uiManifest_.theme },
        { "visualizer", uiManifest_.visualizer },
        { "status", status_ },
        { "compile_ms", lastCompileMs_ },
        { "mix", mixParam_ != nullptr ? mixParam_->get() : 1.0f },
        { "bypass", bypassParam_ != nullptr ? bypassParam_->get() : false },
        { "safety_faults", safetyGuard_.getFaultCount() },
        { "safety_clipped", safetyGuard_.wasRecentlyClipped() },
        { "input_rms_db", safetyGuard_.getInputRmsDb() },
        { "output_rms_db", safetyGuard_.getOutputRmsDb() },
        { "ipc_port", ipcServer_ ? ipcServer_->getPort() : 0 }
    };
    if (summary)
    {
        state["param_count"] = activeParams_.size();
        return state;
    }

    nlohmann::json paramsArr = nlohmann::json::array();
    for (const auto& spec : activeParams_)
    {
        const float realVal = cmajorEngine_.getSlotRealValue (spec.slot);
        const float normVal = spec.realToNormalized (realVal);
        paramsArr.push_back ({
            { "slot", spec.slot },
            { "id", spec.id },
            { "name", spec.name },
            { "value", realVal },
            { "normalized", normVal },
            { "min", spec.minVal },
            { "max", spec.maxVal },
            { "defaultValue", spec.defaultVal },
            { "step", spec.step },
            { "unit", spec.unit },
            { "group", spec.group },
            { "widget", spec.widget },
            { "options", spec.options }
        });
    }

    nlohmann::json padsArr = nlohmann::json::array();
    for (const auto& pad : uiManifest_.xyPads)
    {
        padsArr.push_back ({
            { "label", pad.label },
            { "x", pad.x },
            { "y", pad.y },
            { "group", pad.group }
        });
    }

    nlohmann::json diagsArr = nlohmann::json::array();
    for (const auto& d : lastDiagnostics_)
        diagsArr.push_back (d.toJson());

    state["cmajor_code"] = currentSource_;
    state["ui_manifest"] = uiManifest_.toJson();
    state["params"] = std::move (paramsArr);
    state["xy_pads"] = std::move (padsArr);
    state["diagnostics"] = std::move (diagsArr);
    return state;
}

nlohmann::json EffectorProcessor::handleDeployJson (const nlohmann::json& body)
{
    if (! body.is_object() || ! body.contains ("cmajor_code") || ! body["cmajor_code"].is_string())
    {
        return {
            { "ok", false },
            { "error", "Request body must contain string field 'cmajor_code'." }
        };
    }

    if (body.contains ("mix") && (! body["mix"].is_number() || body["mix"] < 0 || body["mix"] > 1))
        return { { "ok", false }, { "error", "Mix must be between 0 and 1." } };

    std::lock_guard<std::mutex> deployment (deployMutex_);
    const std::string code = body["cmajor_code"].get<std::string>();

    UiManifest nextManifest;
    {
        std::lock_guard<std::mutex> lock (stateMutex_);
        nextManifest = uiManifest_;
        if (body.contains ("ui_manifest") && body["ui_manifest"].is_object())
        {
            nextManifest = UiManifest::fromJson (body["ui_manifest"]);
        }
        status_ = "compiling";
    }
    bumpUiRevision();

    std::map<std::string, float> overrideVals;
    if (body.contains ("param_values") && body["param_values"].is_object())
    {
        for (auto it = body["param_values"].begin(); it != body["param_values"].end(); ++it)
        {
            if (it.value().is_number())
                overrideVals[it.key()] = it.value().get<float>();
        }
    }

    const auto report = cmajorEngine_.compileAndSwap (
        code,
        &nextManifest,
        overrideVals.empty() ? nullptr : &overrideVals);

    if (! report.ok)
    {
        nlohmann::json diags = nlohmann::json::array();
        for (const auto& d : report.diagnostics)
            diags.push_back (d.toJson());

        {
            std::lock_guard<std::mutex> lock (stateMutex_);
            lastDiagnostics_ = report.diagnostics;
            status_ = "error";
        }
        bumpUiRevision();

        return {
            { "ok", false },
            { "error", report.errorSummary },
            { "diagnostics", diags }
        };
    }

    // Update manifest effect name from processor name if caller did not explicitly override
    const bool explicitEffectName = body.contains ("ui_manifest") &&
                                    body["ui_manifest"].is_object() &&
                                    body["ui_manifest"].contains ("effect_name");
    if (! explicitEffectName && ! report.processorName.empty())
        nextManifest.effectName = report.processorName;

    // Update host dynamic parameter slots
    for (int i = 0; i < kMaxParamSlots; ++i)
    {
        auto* slotParam = slotParams_[static_cast<size_t> (i)];
        if (slotParam == nullptr)
            continue;

        if (i < static_cast<int> (report.params.size()))
        {
            const auto& spec = report.params[static_cast<size_t> (i)];
            slotParam->updateSpec (spec, true);
            const float currentReal = cmajorEngine_.getSlotRealValue (i);
            const float normVal = spec.realToNormalized (currentReal);
            if (constructed_.load (std::memory_order_acquire))
                slotParam->setValueNotifyingHost (normVal);
            else
                slotParam->setValue (normVal);
        }
        else
        {
            ParamSpec unused;
            unused.slot = i;
            unused.id = "slot_" + std::to_string (i);
            unused.name = "Slot " + std::to_string (i + 1);
            slotParam->updateSpec (unused, false);
        }
    }

    if (body.contains ("mix") && mixParam_ != nullptr)
        mixParam_->setValueNotifyingHost (body["mix"].get<float>());
    safetyGuard_.resetFaultCounters();

    {
        std::lock_guard<std::mutex> lock (stateMutex_);
        currentSource_ = code;
        uiManifest_ = nextManifest;
        activeParams_ = report.params;
        lastDiagnostics_.clear();
        lastCompileMs_ = report.compileMs;
        status_ = "running";
        if (body.contains ("label") && body["label"].is_string() && ! body["label"].get<std::string>().empty())
            label_ = body["label"].get<std::string>();
    }

    if (constructed_.load (std::memory_order_acquire))
        updateHostDisplay (ChangeDetails().withParameterInfoChanged (true));
    publishDiscoveryNow();
    bumpUiRevision();

    nlohmann::json paramsOut = nlohmann::json::array();
    for (const auto& p : report.params)
    {
        paramsOut.push_back ({
            { "slot", p.slot },
            { "id", p.id },
            { "name", p.name },
            { "min", p.minVal },
            { "max", p.maxVal },
            { "value", cmajorEngine_.getSlotRealValue (p.slot) },
            { "unit", p.unit },
            { "group", p.group },
            { "widget", p.widget }
        });
    }

    return {
        { "ok", true },
        { "instance_id", instanceId_ },
        { "effect_name", nextManifest.effectName },
        { "compile_ms", report.compileMs },
        { "mix", mixParam_ != nullptr ? mixParam_->get() : 1.0f },
        { "params", paramsOut }
    };
}

nlohmann::json EffectorProcessor::handleSetParamsJson (const nlohmann::json& body)
{
    if (! body.is_object())
        return { { "ok", false }, { "error", "Expected JSON object." } };

    std::lock_guard<std::mutex> deployment (deployMutex_);
    nlohmann::json updated = nlohmann::json::object();
    nlohmann::json unknown = nlohmann::json::array();

    if (body.contains ("mix") && body["mix"].is_number() && mixParam_ != nullptr)
    {
        const float v = std::clamp (body["mix"].get<float>(), 0.0f, 1.0f);
        mixParam_->setValueNotifyingHost (v);
        updated["mix"] = v;
    }

    if (body.contains ("bypass") && body["bypass"].is_boolean() && bypassParam_ != nullptr)
    {
        const bool b = body["bypass"].get<bool>();
        bypassParam_->setValueNotifyingHost (b ? 1.0f : 0.0f);
        updated["bypass"] = b;
    }

    if (body.contains ("params") && body["params"].is_object())
    {
        std::vector<ParamSpec> paramsCopy;
        {
            std::lock_guard<std::mutex> lock (stateMutex_);
            paramsCopy = activeParams_;
        }

        for (auto it = body["params"].begin(); it != body["params"].end(); ++it)
        {
            if (! it.value().is_number())
                continue;
            const std::string keyLower = toLowerCopy (it.key());
            const float reqVal = it.value().get<float>();

            const ParamSpec* matched = nullptr;
            for (const auto& spec : paramsCopy)
            {
                if (toLowerCopy (spec.id) == keyLower || toLowerCopy (spec.name) == keyLower)
                {
                    matched = &spec;
                    break;
                }
            }

            if (matched != nullptr)
            {
                const float norm = matched->realToNormalized (reqVal);
                const float clampedReal = matched->normalizedToReal (norm);
                if (auto* slotParam = slotParams_[static_cast<size_t> (matched->slot)])
                    slotParam->setValueNotifyingHost (norm);
                cmajorEngine_.setSlotRealValue (matched->slot, clampedReal);
                updated[matched->id] = clampedReal;
            }
            else
            {
                unknown.push_back (it.key());
            }
        }
    }

    bumpUiRevision();
    return {
        { "ok", true },
        { "updated", updated },
        { "unknown", unknown }
    };
}

nlohmann::json EffectorProcessor::handleSetLabelJson (const nlohmann::json& body)
{
    if (! body.is_object() || ! body.contains ("label") || ! body["label"].is_string())
        return { { "ok", false }, { "error", "Expected string field 'label'." } };

    setLabelFromUi (body["label"].get<std::string>());
    return { { "ok", true }, { "label", body["label"] } };
}

void EffectorProcessor::setSlotNormalizedFromUi (int slot, float normalized)
{
    if (slot < 0 || slot >= kMaxParamSlots)
        return;
    if (auto* p = slotParams_[static_cast<size_t> (slot)])
    {
        p->beginChangeGesture();
        p->setValueNotifyingHost (std::clamp (normalized, 0.0f, 1.0f));
        p->endChangeGesture();
    }
}

void EffectorProcessor::setMixFromUi (float mix)
{
    if (mixParam_ != nullptr)
    {
        mixParam_->beginChangeGesture();
        mixParam_->setValueNotifyingHost (std::clamp (mix, 0.0f, 1.0f));
        mixParam_->endChangeGesture();
        bumpUiRevision();
    }
}

void EffectorProcessor::setBypassFromUi (bool bypass)
{
    if (bypassParam_ != nullptr)
    {
        bypassParam_->beginChangeGesture();
        bypassParam_->setValueNotifyingHost (bypass ? 1.0f : 0.0f);
        bypassParam_->endChangeGesture();
        bumpUiRevision();
    }
}

void EffectorProcessor::setLabelFromUi (const std::string& label)
{
    {
        std::lock_guard<std::mutex> lock (stateMutex_);
        label_ = label;
    }
    publishDiscoveryNow();
    bumpUiRevision();
}

void EffectorProcessor::setThemeFromUi (const std::string& theme)
{
    {
        std::lock_guard<std::mutex> lock (stateMutex_);
        uiManifest_.theme = theme;
    }
    publishDiscoveryNow();
    bumpUiRevision();
}

void EffectorProcessor::setVisualizerFromUi (const std::string& visualizer)
{
    {
        std::lock_guard<std::mutex> lock (stateMutex_);
        uiManifest_.visualizer = visualizer;
    }
    bumpUiRevision();
}

void EffectorProcessor::compileCodeFromUi (const std::string& cmajorCode)
{
    nlohmann::json req { { "cmajor_code", cmajorCode } };
    handleDeployJson (req);
}

void EffectorProcessor::compileCodeFromUiAsync (const std::string& cmajorCode)
{
    uiCompilePool_.addJob ([this, cmajorCode]()
    {
        compileCodeFromUi (cmajorCode);
    });
}

void EffectorProcessor::publishDiscoveryNow()
{
    if (! ipcServer_)
        return;
    std::string label, track, effect, theme;
    {
        std::lock_guard<std::mutex> lock (stateMutex_);
        label = label_;
        track = trackName_;
        effect = uiManifest_.effectName;
        theme = uiManifest_.theme;
    }
    ipcServer_->publishDiscovery (label, track, effect, theme);
}

void EffectorProcessor::timerCallback()
{
    cmajorEngine_.reclaimRetired();
    if (++heartbeatTicks_ >= 3)
    {
        heartbeatTicks_ = 0;
        publishDiscoveryNow();
    }
}

} // namespace eic

juce::AudioProcessor* JUCE_CALLTYPE createPluginFilter()
{
    return new eic::EffectorProcessor();
}
