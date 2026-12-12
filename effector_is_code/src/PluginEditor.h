#pragma once

#include <juce_audio_processors/juce_audio_processors.h>
#include <juce_gui_extra/juce_gui_extra.h>

#include "PluginProcessor.h"

#include <cstdint>
#include <memory>

namespace eic
{

namespace detail
{
juce::WebBrowserComponent::Options withEmbeddedUiResources (juce::WebBrowserComponent::Options options);
}

class EffectorEditor final : public juce::AudioProcessorEditor,
                             private juce::Timer
{
public:
    explicit EffectorEditor (EffectorProcessor& processor);
    ~EffectorEditor() override;

    void paint (juce::Graphics& g) override;
    void resized() override;

private:
    void timerCallback() override;
    void pushStateToWebView();
    void pushTelemetryToWebView();

    EffectorProcessor& processor_;
    std::unique_ptr<juce::WebBrowserComponent> webView_;
    uint64_t lastPushedRevision_ = 0;

    JUCE_DECLARE_NON_COPYABLE_WITH_LEAK_DETECTOR (EffectorEditor)
};

} // namespace eic
