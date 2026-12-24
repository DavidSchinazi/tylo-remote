// Admin page: shows times in the browser's time zone. The server renders them in UTC, which is
// what stays without JavaScript; hovering over a time shows the UTC original.
"use strict";

(() => {
  const format = new Intl.DateTimeFormat(undefined, {
    year: "numeric", month: "short", day: "numeric", hour: "numeric", minute: "2-digit", second: "2-digit",
  });
  document.querySelectorAll("time[datetime]").forEach((el) => {
    const date = new Date(el.dateTime);
    if (isNaN(date)) return;
    el.title = `${el.dateTime} (UTC)`;
    el.textContent = format.format(date);
  });
  const zone = format.resolvedOptions().timeZone;
  document.querySelectorAll(".tz").forEach((el) => { el.textContent = zone; });
})();
