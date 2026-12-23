import { useCallback, useEffect, useId, useRef, useState } from "react";
import { getVersions, noteVersion, restoreVersion } from "../api.js";
import ConfirmDialog from "./ConfirmDialog.jsx";
import ErrorNote from "./ErrorNote.jsx";
import LiveRegion from "./LiveRegion.jsx";
import Spinner from "./Spinner.jsx";

const FIRST_SHOWN = 8;

const when = (iso) =>
  new Date(iso).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });

/* Earlier versions of a saved agent: what differs from now, a note per
   version, and the way back. It lives on Preview, not on Edit agent, because
   Preview shows the agent as saved: there are no unsaved edits here that
   going back could silently throw away.

   Mount it once the agent has been saved. `onRestored` gets the same reply a
   save gives (config, problems, warnings). */
export default function VersionsCard({ agentId, disabled, onRestored }) {
  const [list, setList] = useState(null); // null until the first load settles
  const [err, setErr] = useState("");
  const [showAll, setShowAll] = useState(false);
  const [editing, setEditing] = useState(null); // {number, text}
  const [target, setTarget] = useState(null); // the version to go back to
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState("");
  const summaryRef = useRef(null);
  const uid = useId();
  const noteBtnId = (n) => `${uid}note-${n}`;

  const load = useCallback(() => {
    setErr("");
    return getVersions(agentId)
      .then((r) => setList(r.versions))
      .catch((e) => setErr(`Couldn't load the versions: ${e.message}`));
  }, [agentId]);

  useEffect(() => {
    load();
  }, [load]);

  // Going back removes the button that was pressed, which would leave a
  // keyboard user at the top of the page.
  useEffect(() => {
    if (said) summaryRef.current?.focus();
  }, [said]);

  function closeNote() {
    const id = noteBtnId(editing.number);
    setEditing(null);
    requestAnimationFrame(() => document.getElementById(id)?.focus());
  }

  async function saveNote(e) {
    e.preventDefault();
    setBusy(true);
    setErr("");
    try {
      const { number, note } = await noteVersion(agentId, editing.number, editing.text);
      setList((vs) => vs.map((v) => (v.number === number ? { ...v, note } : v)));
      closeNote();
    } catch (e2) {
      setErr(`Couldn't save the note: ${e2.message}`);
    } finally {
      setBusy(false);
    }
  }

  async function restore() {
    setBusy(true);
    setErr("");
    try {
      const res = await restoreVersion(agentId, target.number);
      onRestored(res);
      await load();
      setSaid(`Went back to version ${target.number}. It is saved as version ${res.version}.`);
    } catch (e) {
      setErr(`Couldn't go back to version ${target.number}: ${e.message}`);
    } finally {
      setTarget(null);
      setBusy(false);
    }
  }

  const shown = showAll ? list : list?.slice(0, FIRST_SHOWN);

  return (
    <details className="adv adv-lg ver-card">
      <summary ref={summaryRef}>
        Versions
        {list && <span className="adv-sum">{list.length} saved</span>}
      </summary>
      <p className="hint ver-intro">
        Each save that changes something is kept here, up to the latest 50. Go
        back to one if an edit made the agent worse. The next call uses it.
      </p>
      <ErrorNote message={err} onRetry={list ? undefined : load} className="mb-4" />
      {!list && !err && <Spinner label="Loading versions" />}
      {list?.length === 0 && (
        <p className="hint">
          No versions yet. The next change you save keeps both the agent as it
          is now and the changed one.
        </p>
      )}
      {shown?.length > 0 && (
        <ul className="docs ver-list">
          {shown.map((v) => (
            <li className="ver" key={v.number}>
              <div className="ver-main">
                <div className="ver-title">
                  Version {v.number}
                  <span className="doc-when"> · {when(v.saved_at)}</span>
                  {v.current && <span className="tag ok ver-now">In use now</span>}
                </div>
                {v.note && editing?.number !== v.number && (
                  <div className="ver-note">{v.note}</div>
                )}
                {!v.current && (
                  <div className="hint">
                    {v.changes.length
                      ? `Different from now: ${v.changes.join(", ")}`
                      : "Same settings as now"}
                  </div>
                )}
              </div>
              {editing?.number === v.number ? (
                <form
                  className="ver-form"
                  onSubmit={saveNote}
                  onKeyDown={(e) => e.key === "Escape" && !busy && closeNote()}
                >
                  <label className="label" htmlFor={`${uid}edit`}>
                    Note for version {v.number}
                  </label>
                  <input
                    id={`${uid}edit`}
                    className="input"
                    maxLength={200}
                    autoFocus
                    value={editing.text}
                    onChange={(e) => setEditing({ number: v.number, text: e.target.value })}
                  />
                  <div className="btn-row">
                    <button className="btn slim" disabled={busy}>
                      {busy ? "Saving…" : "Save note"}
                    </button>
                    <button
                      type="button"
                      className="btn ghost slim"
                      onClick={closeNote}
                      disabled={busy}
                    >
                      Cancel
                    </button>
                  </div>
                </form>
              ) : (
                <div className="ver-acts">
                  <button
                    type="button"
                    className="btn ghost slim"
                    id={noteBtnId(v.number)}
                    onClick={() => setEditing({ number: v.number, text: v.note })}
                    disabled={busy}
                    aria-label={`${v.note ? "Edit" : "Add"} note for version ${v.number}`}
                  >
                    {v.note ? "Edit note" : "Add note"}
                  </button>
                  {v.changes.length > 0 && (
                    <button
                      type="button"
                      className="btn ghost slim"
                      onClick={() => setTarget(v)}
                      disabled={busy || disabled}
                      aria-label={`Go back to version ${v.number}`}
                    >
                      Go back to this
                    </button>
                  )}
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
      {list?.length > FIRST_SHOWN && !showAll && (
        <button
          type="button"
          className="btn ghost slim ver-more"
          onClick={() => setShowAll(true)}
        >
          Show all {list.length} versions
        </button>
      )}
      <LiveRegion message={said} />
      <ConfirmDialog
        open={!!target}
        title={`Go back to version ${target?.number}?`}
        body={`This changes: ${target?.changes.join(", ")}. The next call uses it. A call in progress stays as it is. The agent as it is now stays in the list, so you can return to it.`}
        confirmLabel="Go back"
        busy={busy}
        onConfirm={restore}
        onCancel={() => setTarget(null)}
      />
    </details>
  );
}
