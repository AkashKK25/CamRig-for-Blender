# PhoneCam

An Android phone (ARCore) as a live virtual camera for Blender 5.

## Install

1. **APK:** push this folder to a GitHub repo. Open *Actions > Build*, download `phonecam-apk`, unzip, install on the phone.
2. **Add-on:** in Blender, *Edit > Preferences > Get Extensions > (arrow menu) > Install from Disk*, pick `phonecam_addon.zip`.

## Use

1. In the 3D viewport press **N > PhoneCam > Start server**. Allow Blender through the firewall (private networks).
2. In the app tap **Connect**; enter the IP and PIN shown in Blender. Phone and PC on the same Wi-Fi (5 GHz is best).
3. Move the phone slowly for a few seconds until tracking says `ok`, then tap **Level** or **Match**.

**USB (lowest lag):** with USB debugging on, run `adb reverse tcp:7007 tcp:7007` and connect to `127.0.0.1`.

## Controls

| Button | Does |
|---|---|
| Level | Camera tilt and roll match how you hold the phone; heading and position stay |
| Match | Follow from the camera's current pose, with no jump |
| Live / Hold | Follow or freeze. Hold, reposition yourself, Live again |
| Set home / Reset | Save a camera pose / return to it |
| Record / Stop | Stop rewinds and puts the camera back at the take's start |
| Apply take | Re-key the last take with the current ticks, locks, scale and smoothing |
| Revert | Restore the animation from before the last take |
| Volume up / down | Record-Stop / Live-Hold |

**Only ticked channels are driven and keyed.** Untick Location to keep your existing path and record rotation only.
Moving the Zoom or Focus slider ticks that channel.

## Good to know

- Takes are written into a copy of the camera's action (`Camera_take1`); the original is kept.
- Revert and Apply work on the last take, until the server is stopped or the file reloaded.
- The preview uses your 3D viewport's shading. Solid mode is fastest.
- A Track To or other constraint on the camera overrides phone rotation.
- Tracking needs light and visible detail; blank walls and fast swings cause jitter.
