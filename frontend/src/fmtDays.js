// "2026-12-16" and "2026-12-22" as "16 to 22 Dec", in the reader's own order
// of day and month. The year shows only when it is not this one.
export function fmtDays(start, end, now = new Date(), locale = undefined) {
  const at = (d) => new Date(`${d}T12:00:00`);
  const [a, b] = [at(start), at(end)];
  const thisYear = [a, b].every((d) => d.getFullYear() === now.getFullYear());
  return new Intl.DateTimeFormat(locale, {
    day: "numeric",
    month: "short",
    ...(thisYear ? {} : { year: "numeric" }),
  })
    .formatRange(a, b)
    .replace(/\s*\u2013\s*/, " to ");
}
