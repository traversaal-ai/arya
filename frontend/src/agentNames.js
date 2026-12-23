/* Two agents called the same thing cannot be told apart in a list, a filter
   or a transcript. These two helpers are the whole rule: a new name must be
   free, and where old duplicates exist the business name is shown too. */

const key = (s) => (s || "").trim().toLowerCase();

// The saved agent already using this name, or null. `ownId` is the agent
// being edited, which is allowed to keep its own name.
export function nameTakenBy(agents, name, ownId) {
  const want = key(name);
  if (!want) return null;
  return (agents || []).find((a) => a.id !== ownId && key(a.name) === want) || null;
}

// Label for a plain-text list such as a <select>: the name alone when it is
// unique, with the business name behind it when it is not.
export function agentLabel(agent, agents) {
  return agent.business_name && nameTakenBy(agents, agent.name, agent.id)
    ? `${agent.name} (${agent.business_name})`
    : agent.name;
}
