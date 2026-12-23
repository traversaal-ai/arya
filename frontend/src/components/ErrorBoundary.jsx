import { Component } from "react";

/* One record with an unexpected shape used to leave a white page with no way
   back. Give it a `key` that changes with the screen, so that moving on
   clears it. `onHome` is left out where there is no Home (the widget). */
export default class ErrorBoundary extends Component {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  componentDidCatch(error, info) {
    console.error("screen failed to render", error, info?.componentStack);
  }

  render() {
    if (!this.state.failed) return this.props.children;
    const { onHome } = this.props;
    return (
      <div className="crash" role="alert">
        <h1 className="h-serif">This page couldn't be shown</h1>
        <p className="sub">
          Something in it was not as expected. Your saved agents and
          conversations are not affected.
        </p>
        <div className="btn-row">
          {onHome && (
            <button type="button" className="btn ghost" onClick={onHome}>
              Go to Home
            </button>
          )}
          <button
            type="button"
            className="btn"
            onClick={() =>
              onHome ? this.setState({ failed: false }) : location.reload()
            }
          >
            Try again
          </button>
        </div>
      </div>
    );
  }
}
