# Miami VPN sharing · commissioning

Keep sharing off during provisioning. The setup and recovery hotspot is separate.
Install the HA app and the matching Pi build; the new namespace and gateway must
both be loaded together on restart. Do not restart a kiosk with a wired client
still attached: disconnect the client and turn sharing off first.

1. Configure the fleet hotspot password once in the HA app configuration
   (hotspot_password). HA sends it to each selected Pi inside an encrypted job.
   The local Pi form requires an explicit password. Avoid reusing an existing
   upstream SSID at the same location; choose a separate name for testing.
2. For a wired device, verify Wi-Fi internet, the Miami exit, and an empty
   Ethernet jack. Enable wired sharing, then attach only the single client.
   Never attach this output to a switch or router.
3. For a Wi-Fi hotspot, turn wired sharing off. Attach eth0 to a LAN that
   provides internet. Verify Ethernet is the default route and a management
   check-in succeeds. Select Auto, Built-in or USB. Auto prefers an AP-capable
   USB Wi-Fi device and can interrupt clients when changing radios. USB-only
   waits for the adapter. The AP uses WPA2 on 2.4 GHz, IPv4 DHCP 172.31.250.10–99.
4. On a test client verify DHCP, DNS and the Miami public exit. Check that both
   private LANs are blocked in Internet only and reachable in Full. Stop the
   test exit temporarily in a lab and verify clients lose internet rather than
   switching to the upstream provider. Restore and check recovery. Test removal
   and reinsertion of USB, Ethernet loss, reboot and Off before fleet release.
5. Off should remove the hotspot, DHCP and policy routes and restore the old
   Wi-Fi profile. Verify HA is still receiving heartbeats and the TV is playing.
   Do not roll out until the actual radio, firewall and failover tests pass.
