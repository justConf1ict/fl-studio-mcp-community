#pragma once

#include <juce_audio_processors/juce_audio_processors.h>

#include "dsp/CmajorEngine.h"
#include "dsp/SafetyGuard.h"
#include "ipc/InstanceServer.h"
#include "model/EffectTypes.h"

#include <array>
#include <atomic>
#include <memory>
#include <mutex>
#include <string>
#include <vector>

namespace eic
{

class DynamicSlotParameter final : public juce::AudioProcessorParameterWithID
{
public:
    DynamicSlotParameter (int slotIndex, std::function<void (int, float)> onChanged);

    void updateSpec (const ParamSpec& spec, bool hasActiveSpec);
    ParamSpec getSpec() const;
    bool isActive() const noexcept { return active_.load (std::memory_order_relaxed); }

    float getValue() const override { return normalized_.load (std::memory_order_relaxed); }
    void setValue (float newValue) override;
    float getDefaultValue() const override;
    juce::String getName (int maximumStringLength) const override;
    juce::String getLabel() const override;
    juce::String getText (float normalizedValue, int maximumStringLength) const override;
    float getValueForText (const juce::String& text) const override;
    bool isAutomatable() const override { return true; }

private:
    int slotIndex_ = 0;
    std::function<void (int, float)> onChanged_;
    std::atomic<float> normalized_ { 0.0f };
    std::atomic<bool> active_ { false };
    mutable std::mutex specMutex_;
    ParamSpec spec_;
};

class EffectorProcessor final : public juce::AudioProcessor,
                                private juce::Timer
{
public:
    EffectorProcessor();
    ~EffectorProcessor() override;

    void prepareToPlay (double sampleRate, int samplesPerBlock) override;
    void releaseResources() override;
    bool isBusesLayoutSupported (const BusesLayout& layouts) const override;
    void processBlock (juce::AudioBuffer<float>&, juce::MidiBuffer&) override;

    juce::AudioProcessorEditor* createEditor() override;
    bool hasEditor() const override { return true; }

    const juce::String getName() const override { return "EffectorIsCode"; }
    bool acceptsMidi() const override { return false; }
    bool producesMidi() const override { return false; }
    bool isMidiEffect() const override { return false; }
    double getTailLengthSeconds() const override { return 0.5; }

    int getNumPrograms() override { return 1; }
    int getCurrentProgram() override { return 0; }
    void setCurrentProgram (int) override {}
    const juce::String getProgramName (int) override { return "Default"; }
    void changeProgramName (int, const juce::String&) override {}

    void getStateInformation (juce::MemoryBlock& destData) override;
    void setStateInformation (const void* data, int sizeInBytes) override;
    void updateTrackProperties (const TrackProperties& properties) override;

    // UI & IPC bridge actions
    nlohmann::json buildStateJson (bool summary = false) const;
    nlohmann::json handleDeployJson (const nlohmann::json& body);
    nlohmann::json handleSetParamsJson (const nlohmann::json& body);
    nlohmann::json handleSetLabelJson (const nlohmann::json& body);

    void setSlotNormalizedFromUi (int slot, float normalized);
    void setMixFromUi (float mix);
    void setBypassFromUi (bool bypass);
    void setLabelFromUi (const std::string& label);
    void setThemeFromUi (const std::string& theme);
    void setVisualizerFromUi (const std::string& visualizer);
    void compileCodeFromUi (const std::string& cmajorCode);
    void compileCodeFromUiAsync (const std::string& cmajorCode);

    TelemetrySnapshot readTelemetry() const { return safetyGuard_.readTelemetry(); }
    uint64_t getUiRevision() const noexcept { return uiRevision_.load (std::memory_order_acquire); }

private:
    void timerCallback() override;
    void syncDynamicSlotToEngine (int slot, float normalized);
    void publishDiscoveryNow();
    void bumpUiRevision() noexcept { uiRevision_.fetch_add (1, std::memory_order_release); }

    std::string instanceId_;
    CmajorEngine cmajorEngine_;
    SafetyGuard safetyGuard_;
    std::unique_ptr<InstanceServer> ipcServer_;

    // Host-owned parameter pointers (managed by AudioProcessor)
    juce::AudioParameterFloat* mixParam_ = nullptr;
    juce::AudioParameterBool* bypassParam_ = nullptr;
    std::array<DynamicSlotParameter*, kMaxParamSlots> slotParams_ {};

    mutable std::mutex stateMutex_;
    // Serialise patch changes without holding the state lock during compilation.
    std::mutex deployMutex_;
    std::string label_ = "Mixer Track";
    std::string trackName_;
    UiManifest uiManifest_;
    std::string currentSource_;
    std::vector<ParamSpec> activeParams_;
    std::vector<CompileDiagnostic> lastDiagnostics_;
    std::string status_ = "running";
    int lastCompileMs_ = 0;

    std::atomic<bool> constructed_ { false };
    std::atomic<uint64_t> uiRevision_ { 1 };
    juce::AudioBuffer<float> dryCopyBuffer_;
    juce::ThreadPool uiCompilePool_ { 1 };
    int heartbeatTicks_ = 0;

    JUCE_DECLARE_NON_COPYABLE_WITH_LEAK_DETECTOR (EffectorProcessor)
};

} // namespace eic
