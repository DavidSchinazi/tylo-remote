# Installing the bridge on site

What to bring: the flashed ATOM Matrix, a USB-C cable and a USB power adapter, and a phone with
the official app (to compare) and the tylo-remote access link.

## Before you go

- [ ] The installation site's Wi-Fi network is in `config.local.yaml` (name and password exactly
      as typed on the router), and the firmware was built and flashed after adding it.
- [ ] Bench test at home: with your own network also listed, the centre LED turns steady green and
      the device shows **online** on the admin page.
- [ ] The server is deployed and reachable at your domain over HTTPS.
- [ ] Access links are created for the people who will use it (QR codes on the admin page).
- [ ] Optional: a spare ATOM Matrix flashed with the same firmware.

## On site

1. [ ] Check the panel works with the official app on the same Wi-Fi. If the official app can't
       see the sauna, tylo-remote won't either: fix that first (panel on Wi-Fi, same network,
       no "client isolation" on the guest network).
2. [ ] Plug the ATOM Matrix into USB power somewhere with good Wi-Fi, ideally near the router.
       It doesn't need to be near the sauna, only on the same network. Keep it away from the
       sauna's heat and moisture.
3. [ ] Centre LED: blinking blue → blinking yellow → steady green within a minute.
       - Stuck on blue: wrong Wi-Fi name or password, or out of range.
       - Stuck on yellow: the network blocks outgoing HTTPS, or the server is down.
4. [ ] Inner corners turn white within ~10 s: logged in to the panel.
       - Off: the panel isn't found. Is it on the same network? Some routers block broadcasts
         between Wi-Fi clients; set `panel_host` to the panel's IP as a workaround.
       - Red: the app's Status tab (and the admin page) shows why. *Wrong PIN*: set `pin` and update. *No door
         switch*: the panel refuses remote control without a door switch installed; that's a
         safety rule of the sauna, not something to work around.
5. [ ] On your phone, over mobile data (Wi-Fi off), open the access link: the current temperature
       shows. Turn the light on and off. Watch the panel change.
6. [ ] Start the sauna from the phone, check the panel shows it heating, then stop it.
7. [ ] Add the app to the home screen on each person's phone (Share → Add to Home Screen) and try
       it once from there.
8. [ ] Optional: give the ATOM Matrix a DHCP reservation on the router.

## After you leave

- The admin page shows "last seen" for the bridge and every access link; the audit log shows
  every command.
- Updates go over the air. If the bridge ever goes offline for good, unplugging and replugging it
  is the only thing anyone on site needs to do.
