// One plain line when the browser gives us no microphone. Without it the
// screen says "Listening" and hears nothing, so the agent looks broken.
// Used by the builder's call screen and the widget, so no admin-API import.
import { useLocalParticipant } from "@livekit/components-react";
import { MediaDeviceFailure } from "livekit-client";

const COPY = {
  [MediaDeviceFailure.NotFound]:
    "No microphone was found. Connect one and press the microphone button, or type below.",
  [MediaDeviceFailure.DeviceInUse]:
    "Another app is using the microphone. Close it and press the microphone button, or type below.",
};
const BLOCKED =
  "The microphone is blocked. Allow it in your browser and press the microphone button, or type below.";

export default function MicNotice() {
  const { isMicrophoneEnabled, lastMicrophoneError } = useLocalParticipant();
  if (isMicrophoneEnabled || !lastMicrophoneError) return null;
  const failure = MediaDeviceFailure.getFailure(lastMicrophoneError);
  return (
    <div className="mic-note" role="alert">
      {COPY[failure] || BLOCKED}
    </div>
  );
}
