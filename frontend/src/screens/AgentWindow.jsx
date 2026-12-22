import { useEffect, useRef, useState } from "react";
import {
  LiveKitRoom,
  RoomAudioRenderer,
  useIsSpeaking,
  useLocalParticipant,
  useRoomContext,
  useVoiceAssistant,
} from "@livekit/components-react";
import { endConversation } from "../api.js";
import Transcript from "../components/Transcript.jsx";
import ChatInput from "../components/ChatInput.jsx";
import ConfirmDialog from "../components/ConfirmDialog.jsx";
import Menu from "../components/Menu.jsx";
import ThemeToggle from "../components/ThemeToggle.jsx";
import MicNotice from "../call/MicNotice.jsx";
import CallLayout, { DisabledInputRow } from "../call/CallLayout.jsx";
import {
  CallButton,
  Connecting,
  EndCallButton,
  MicToggle,
  STATE_ANNOUNCE,
  STATE_TEXT,
  fmtDuration,
} from "../call/CallControls.jsx";

// How long to wait before saying the call did not connect. An agent that has
// joined but is still loading gets longer: models that run on this server can
// take a while on the first call.
const NO_AGENT_MS = 30000;
const AGENT_LOADING_MS = 90000;

/* What the call actually contained, in the slot the disabled input used to
   occupy. This is the last thing every user sees in the product's core loop;
   it used to be the word "Call ended" three times over a dead form field. */
function CallSummary({ lost, failed, durationMs, stats }) {
  const cited = [...stats.files];
  if (stats.web) cited.push("web search");
  if (failed) {
    return (
      <div className="input-area">
        <div className="callsum" role="alert">
          <div className="callsum-title">The call didn't connect</div>
          <div className="callsum-src">{failed}</div>
        </div>
      </div>
    );
  }
  return (
    <div className="input-area">
      <div className="callsum">
        <div className="callsum-title">
          {lost ? "Connection lost" : "Conversation ended"}
        </div>
        <div className="callsum-grid">
          <span className="callsum-item">
            Length <b>{fmtDuration(durationMs)}</b>
          </span>
          <span className="callsum-item">
            Turns <b>{stats.turns}</b>
          </span>
        </div>
        {cited.length > 0 && (
          <div className="callsum-src">
            Answered using {cited.join(", ")}.
          </div>
        )}
        {lost && (
          <div className="callsum-src">
            The connection dropped or the agent timed out. Reconnect to pick
            up with a new conversation; this transcript stays here.
          </div>
        )}
      </div>
    </div>
  );
}

function CallUI({ cfg, banner, ended, lost, failed, starting, startErr, onEnd, onFail, onStartCall, menuItems }) {
  const room = useRoomContext();
  const { state, audioTrack, agent } = useVoiceAssistant();
  const { localParticipant, isMicrophoneEnabled } = useLocalParticipant();
  const speaking = useIsSpeaking(localParticipant);
  // Pending-dots gate: only during a live turn where the agent is actually
  // listening, with the mic on. Kills the false triggers seen in testing —
  // connection-phase noise, and the greeting's echo picked up by the mic
  // (state is "speaking" then, not "listening").
  const userSpeaking =
    !ended && isMicrophoneEnabled && state === "listening" && speaking;
  const [typed, setTyped] = useState([]);
  const [sendErr, setSendErr] = useState(false);
  // Optimistic echo for anything typed, from the chat box or by tapping an
  // option card; the bubble shows before the publish resolves.
  const echoTyped = (text) => {
    setSendErr(false);
    setTyped((m) => [...m, { id: `typed-${Date.now()}`, text, ts: Date.now() }]);
  };
  // The publish resolved: mark the newest unsent echo of that text as sent
  // (the small tick on the bubble).
  const ackTyped = (text) => {
    setTyped((m) => {
      const i = m.map((r) => !r.sent && r.text === text).lastIndexOf(true);
      if (i < 0) return m;
      const next = m.slice();
      next[i] = { ...next[i], sent: true };
      return next;
    });
  };
  const [stats, setStats] = useState({ turns: 0, files: [], web: false });

  const showState = ended ? "idle" : state;
  const connected = ["listening", "thinking", "speaking"].includes(state);

  // Call clock: starts at the first genuinely-connected state, stops when the
  // call ends, so the summary can report a real length.
  const [startedAt, setStartedAt] = useState(null);
  const [endedAt, setEndedAt] = useState(null);
  useEffect(() => {
    if (connected && startedAt == null) setStartedAt(Date.now());
  }, [connected, startedAt]);
  useEffect(() => {
    if (ended && endedAt == null) setEndedAt(Date.now());
  }, [ended, endedAt]);

  // "Connecting" used to have no end: with the voice service or the agent
  // down, the screen waited for ever. The clock restarts once the agent has
  // joined and is loading.
  const joined = !!agent;
  useEffect(() => {
    if (ended || startedAt != null) return;
    const t = setTimeout(() => {
      onFail(
        joined
          ? "The agent joined but didn't get ready in time. Try again; the first call after a restart can be slow."
          : "The agent didn't answer within 30 seconds. Check that Arya's services are running, then try again."
      );
      room?.disconnect();
    }, joined ? AGENT_LOADING_MS : NO_AGENT_MS);
    return () => clearTimeout(t);
  }, [ended, startedAt, joined, room]); // eslint-disable-line react-hooks/exhaustive-deps

  // No "say something" placeholder while the call is spinning up — show
  // progress until the first transcript row lands.
  const empty = ended ? (
    <div className="pm-empty">
      {failed ? "Nothing was said." : "Conversation ended."}
    </div>
  ) : connected ? (
    <Connecting text="Starting the conversation…" />
  ) : (
    <Connecting />
  );

  const controls = ended ? (
    // Home lives in the ⋮ menu — one button under the orb, centered.
    <CallButton
      busy={starting}
      onClick={onStartCall}
      label={failed ? "Try again" : lost ? "Reconnect" : "New conversation"}
    />
  ) : (
    <>
      <MicToggle />
      <EndCallButton
        onEnd={() => {
          onEnd();
          room?.disconnect();
        }}
      />
    </>
  );

  const endedLabel = failed
    ? "Couldn't connect"
    : lost ? "Connection lost" : "Conversation ended";

  return (
      <CallLayout
        name={cfg?.name || "Arya"}
        topRight={<><Menu items={menuItems} /><ThemeToggle /></>}
        banner={banner}
        orbState={showState}
        audioTrack={ended ? null : audioTrack}
        stateLabel={ended ? endedLabel : STATE_TEXT[state] || "Ready"}
        announce={ended ? endedLabel : STATE_ANNOUNCE[state] || ""}
        controls={controls}
        startErr={ended ? startErr : ""}
        right={
          <>
            <Transcript
              typed={typed}
              localIdentity={localParticipant?.identity}
              empty={empty}
              userSpeaking={userSpeaking}
              onStats={setStats}
              onPickSent={ended ? undefined : echoTyped}
              onPickFail={() => setSendErr(true)}
              onPickAck={ackTyped}
            />
            {ended ? (
              <CallSummary
                lost={lost}
                failed={failed}
                durationMs={
                  startedAt != null && endedAt != null ? endedAt - startedAt : null
                }
                stats={stats}
              />
            ) : (
              <div className="input-area">
                {sendErr && (
                  <div className="err" role="alert" style={{ margin: "0 0 8px" }}>
                    Message didn't send. Check the conversation is still connected.
                  </div>
                )}
                <MicNotice />
                <div className="input-row">
                  <ChatInput onSent={echoTyped} onFail={() => setSendErr(true)} onAck={ackTyped} />
                </div>
              </div>
            )}
          </>
        }
      />
  );
}

export default function AgentWindow({
  cfg,
  conv,
  banner,
  onStartCall,
  onEnded,
  onEdit,
  onPreview,
  onHistory,
  onInsights,
  onVisitors,
  onPublish,
  onHome,
}) {
  // ended flips on any disconnect: the end-call button, the worker's
  // inactivity watchdog deleting the room, or a drop. `lost` separates the
  // ones the user didn't ask for — those used to render the identical "Call
  // ended" screen, so a dropped call was indistinguishable from a hang-up.
  const [ended, setEnded] = useState(false);
  const [lost, setLost] = useState(false);
  const [starting, setStarting] = useState(false);
  const [startErr, setStartErr] = useState("");
  // Intent, not a LiveKit reason code: this is the one signal we own outright,
  // so it can't drift with the client library's enum.
  const hungUpRef = useRef(false);
  // Set when the call never connected: the sentence that says why.
  const [failed, setFailed] = useState("");
  // The menu pick waiting for "End call", or null.
  const [leaving, setLeaving] = useState(null);

  const live = !!conv;

  async function endNow() {
    hungUpRef.current = true;
    setEnded(true);
    onEnded?.(conv.conversation_id);
    try {
      await endConversation(conv.conversation_id); // deletes the room
    } catch (e) {
      // Room may already be gone (watchdog, double click) — but keep the
      // evidence visible: a silent swallow here hid a real failure once.
      console.error("end conversation failed", e);
    }
  }

  function fail(message) {
    if (hungUpRef.current) return; // already over, for a reason we know
    setFailed(message);
    endNow();
  }

  // Closing the tab or refreshing used to leave the agent talking to an empty
  // room until it timed out. The request is marked to outlive the page.
  useEffect(() => {
    if (!live || ended) return;
    const onLeave = () => {
      hungUpRef.current = true;
      onEnded?.(conv.conversation_id);
      endConversation(conv.conversation_id, { keepalive: true }).catch(() => {});
    };
    window.addEventListener("pagehide", onLeave);
    return () => window.removeEventListener("pagehide", onLeave);
  }, [live, ended]); // eslint-disable-line react-hooks/exhaustive-deps

  // Creates the room + worker; on success App swaps `conv` and this window
  // remounts fresh (key change), so no state reset is needed here.
  async function startCall() {
    setStarting(true);
    setStartErr("");
    try {
      await onStartCall();
    } catch (e) {
      setStartErr(e.message);
      setStarting(false);
    }
  }

  // Leaving mid-call hangs up, so it asks first. Once confirmed the screen
  // changes straight away; ending the room finishes in the background.
  function navTo(go) {
    if (live && !ended) setLeaving(() => go);
    else go();
  }
  // Grouped by intent (manager-specified IA): agent lifecycle actions under
  // Configure & Deploy, observability under Monitor. Home leads unheaded —
  // it is a destination, not a category.
  const menuItems = [
    { label: "Home", onPick: () => navTo(onHome) },
    { heading: "Configure & Deploy" },
    { label: "Edit agent", onPick: () => navTo(onEdit) },
    // Back to the Preview screen this call was started from.
    { label: "Preview agent", onPick: () => navTo(onPreview) },
    // Opens Publish & deploy: keys/limits when already published, the
    // publish card when not — the destination screen tells them apart.
    { label: "Publish & deploy", onPick: () => navTo(onPublish) },
    { heading: "Monitor" },
    { label: "Dashboard", onPick: () => navTo(onInsights) },
    { label: "Conversations", onPick: () => navTo(onHistory) },
    { label: "Visitors", onPick: () => navTo(onVisitors) },
  ];

  // Ready state: no room or worker exists yet — the green button creates
  // the conversation, so the greeting plays only once someone is listening.
  if (!live) {
    return (
      <div className="callframe">
          <CallLayout
            name={cfg?.name || "Arya"}
            topRight={<><Menu items={menuItems} /><ThemeToggle /></>}
            banner={banner}
            orbState="idle"
            stateLabel={starting ? "Connecting…" : "Ready"}
            announce={
              starting ? "Connecting to your agent" : "Ready to talk to your agent"
            }
            controls={
              <CallButton busy={starting} onClick={startCall} label="Start conversation" />
            }
            startErr={startErr}
            right={
              <>
                <div className="messages">
                  {starting ? (
                    <Connecting />
                  ) : (
                    <div className="pm-empty">
                      Ready when you are. Press the green button to start a conversation.
                    </div>
                  )}
                </div>
                <DisabledInputRow message="Start a conversation to type to your agent." />
              </>
            }
          />
      </div>
    );
  }

  return (
    <div className="callframe">
        <LiveKitRoom
          serverUrl={conv.ws_url}
          token={conv.token}
          connect
          audio
          video={false}
          className="callroom"
          onDisconnected={() => {
            setEnded(true);
            if (!hungUpRef.current) setLost(true);
          }}
          onError={(e) => {
            // A blocked microphone lands here too, and that call carries on.
            // "Cancelled" is our own disconnect, not a failure.
            if (e?.name === "ConnectionError" && e.reasonName !== "Cancelled") {
              fail(
                "The connection to the voice service failed. Check that Arya's services are running and your internet connection works, then try again."
              );
            }
          }}
        >
          <RoomAudioRenderer />
          <CallUI
            cfg={cfg}
            banner={banner}
            ended={ended}
            lost={lost}
            failed={failed}
            starting={starting}
            startErr={startErr}
            onEnd={endNow}
            onFail={fail}
            onStartCall={startCall}
            menuItems={menuItems}
          />
        </LiveKitRoom>
        <ConfirmDialog
          open={!!leaving && !ended}
          title="End this call?"
          body="Leaving this screen ends the conversation. The transcript is kept in Conversations."
          confirmLabel="End call and leave"
          danger
          onConfirm={() => {
            const go = leaving;
            setLeaving(null);
            endNow();
            go();
          }}
          onCancel={() => setLeaving(null)}
        />
    </div>
  );
}
