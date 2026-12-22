import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";

/* Small ⓘ button that toggles an inline panel of help.

   It's a disclosure, not a tooltip. It previously declared role="tooltip"
   while also setting aria-expanded — a contradiction: tooltips are passive
   descriptions, and this holds headings, ordered lists and links. It's now
   an expanded/collapsed region wired to the button with aria-controls.

   The old click interception (preventDefault + a manual window.open for
   links) existed only because these cards were <label> elements, so any
   click inside toggled the card's radio. The cards are divs now and skip
   clicks originating in .info-pop, so the links are just links again. */
export default function InfoIcon({ children, label = "More info" }) {
  const [open, setOpen] = useState(false);
  const wrapRef = useRef(null);
  const popRef = useRef(null);
  // How far the panel has to move sideways to stay on screen. It opens from
  // the icon's left edge, so an icon near the right side pushed it out.
  const [shift, setShift] = useState(0);
  const panelId = useId();

  useEffect(() => {
    if (!open) return;
    function onDown(e) {
      if (wrapRef.current && !wrapRef.current.contains(e.target)) setOpen(false);
    }
    function onKey(e) {
      if (e.key === "Escape") setOpen(false);
    }
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  useLayoutEffect(() => {
    if (!open) return;
    const GAP = 12;
    function place() {
      const wrap = wrapRef.current?.getBoundingClientRect();
      const pop = popRef.current;
      if (!wrap || !pop) return;
      const room = document.documentElement.clientWidth - GAP - pop.offsetWidth;
      setShift(Math.round(Math.max(GAP, Math.min(wrap.left, room)) - wrap.left));
    }
    place();
    window.addEventListener("resize", place);
    return () => window.removeEventListener("resize", place);
  }, [open]);

  return (
    <span className="info-wrap" ref={wrapRef}>
      <button
        type="button"
        className="info-btn"
        aria-label={label}
        aria-expanded={open}
        aria-controls={panelId}
        onClick={() => setOpen((o) => !o)}
      >
        i
      </button>
      {open && (
        <span
          className="info-pop"
          ref={popRef}
          id={panelId}
          role="group"
          aria-label={label}
          style={{ left: shift }}
        >
          {children}
        </span>
      )}
    </span>
  );
}
