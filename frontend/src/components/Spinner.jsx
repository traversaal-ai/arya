/* The app's one loading sign. The words are for a screen reader, which
   cannot see the ring turn. */
export default function Spinner({ label = "Loading" }) {
  return (
    <div role="status">
      <div className="spin" aria-hidden="true" />
      <span className="sr-only">{label}</span>
    </div>
  );
}
