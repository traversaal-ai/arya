/* What the owner of published agents should hear about on the Deployments
   screen. An older engine does not send `warnings`; it then has none. */

/* One entry per warning with the agents it is about, instead of the same
   sentence under every row. */
export function endingSoon(deployments, unpublished = []) {
  const byText = new Map();
  const add = (row, name) => {
    for (const text of row.warnings || []) {
      byText.set(text, [...(byText.get(text) || []), name]);
    }
  };
  for (const d of deployments) add(d, d.agent_name || d.agent_id);
  for (const a of unpublished) add(a, `${a.name} (not published)`);
  return [...byText].map(([text, agents]) => ({ text, agents }));
}

/* Live on a public server, but no website may embed it. Not on a local
   builder, where only this computer can reach the agent anyway. */
export function noWebsites(d) {
  return d.status === "active" && !d.orphaned && !d.public_base_is_local
    && d.allowed_origins.length === 0;
}
