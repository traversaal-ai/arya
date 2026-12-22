# Widget demo page

A standalone static page (`index.html`) for testing the embed widget
outside the builder, the way a real customer would paste it into their
site. It uses the app's own colours and font (Geist, in `fonts/`, SIL Open
Font License) and loads nothing from other websites.

The page has no agent of its own. Give it one in the address:
`?key=pk_YOUR_KEY`, and optionally a button colour, `&accent=%23708090`.
Without a key it shows a note explaining where to get one.

## Test against the local stack

1. Have the stack running: `docker compose up -d` (the widget loader is
   served by the api container at `http://localhost:8000/arya-widget.js`).
2. In the builder, open your agent's Preview, press **Publish & deploy**,
   then **Publish this agent**. Copy the **Public key**.
3. Serve this folder on any port:

   ```bash
   cd demo && python3 -m http.server 5500
   ```

4. Open it with the key as a query param (no file editing needed):

   ```
   http://localhost:5500/?key=pk_YOUR_KEY
   ```

The bubble appears bottom-right. Click it and talk.

## Test against a deployed engine

Change `ENGINE` in the script at the end of `index.html` to the engine's
address, then open the page with a key published on that engine. The address
is not a query parameter on purpose: a link to this page must not be able to
load a script from anywhere.

See [docs/DEPLOYMENT.md](../docs/DEPLOYMENT.md) for deploying an engine.

## If the bubble does not appear or errors

- **Allowed websites**: if the deployment's allowed-origins list is not
  empty, it must contain this page's exact origin, port included
  (`http://localhost:5500`). An empty list allows any origin, which is
  fine for local testing but should be locked down before going live.
- **Microphone**: browsers only grant the mic on secure contexts.
  `http://localhost` counts; opening the file directly (`file:///...`)
  does not. Always go through a server.
- **Engine down**: the page says "Arya is not answering" when the script
  cannot be loaded. Check that `ENGINE` is right and the stack is running.
- **"This assistant is unavailable"**: the key is wrong or was rotated.
- **The panel shows a browser error**: this page's address is missing from
  Allowed websites.
- Use `http://localhost:5500`, not `http://0.0.0.0:5500` (0.0.0.0 is a
  listen address, not a browsable one).
