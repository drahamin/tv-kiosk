# Pi TV Kiosk 1.3.1

Base: ba890cb2. Requires no new credentials, network rights, resolution changes or OS upgrade.

- Dual HDMI: keep the five-second fullscreen guard, but skip XWayland moves,
  resizes and raises when the windows already fit. Prefer reduced motion on
  dual displays. Leave timers for both visible dashboards running.
- The Baiamonte edge revalidates static assets and map tiles. Weather and radar
  tile requests bypass the old long-lived cache. Direct dashboards and Mom's
  separate proxy continue to use their own cache policies.
- Reduce duplicate systemctl calls, prioritize rendering over maintenance and
  send CPU counters, available RAM, swap and optional memory stalls on the
  existing check-in. No extra polling process. Pi 3 zram-only systems skip
  swap read-ahead. No change to clocks, voltage, swap capacity or disk swap.
- Continue checking releases every five minutes. After a full successful setup,
  healthy unchanged units can skip repeat setup for up to one hour. Missing
  reports, changed configuration, service faults and failed checks retain
  repair behavior.

## Deployment

Install the matching Miami HA panel first. New and old agents can coexist.
The panel shows up to 30 check-ins. CPU needs two samples in the same boot.
Memory stalls are unavailable without kernel PSI support; that is not 0%.

Validate on Office before releasing main: confirm advancing pages, heartbeat,
browser, remote, OS timer and current installation. Verify both 4K windows on
the 75, including a window drift correction, then Mom via HA. Keep Bedroom
OS maintenance deferred during undervoltage. Compare equivalent workloads and
temperatures before claiming any improvement.

For rollback, revert the release commit on top of main and publish the new
forward revision through Miami HA. Do not force a downgrade or rewind main.
The repair stamp is revision-specific and volatile. Restore the backed-up HA
app if necessary. No database schema migration is required.
