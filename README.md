<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/radecke/ha-kindle-sync/main/custom_components/kindle_sync/brand/dark_logo@2x.png">
    <img alt="Kindle Sync for Music Assistant" src="https://raw.githubusercontent.com/radecke/ha-kindle-sync/main/custom_components/kindle_sync/brand/logo@2x.png" width="412">
  </picture>
</p>

# Kindle Sync for Music Assistant

This is a Home Assistant custom integration. It keeps the position of an Audible audiobook the same on Home Assistant and on your Kindle devices.
You play the audiobook through [Music Assistant](https://music-assistant.io). The integration sends the position to your Amazon account. A Kindle e-reader, the Kindle app and the Audible app show the same place. The sync works in both directions. A diagnostic sensor shows the last sync.

## Contents

- [How it works](#how-it-works)
- [Requirements](#requirements)
- [Installation](#installation)
- [Setup](#setup)
- [Entities](#entities)
- [Reauthentication](#reauthentication)
- [Remove the integration](#remove-the-integration)
- [Limitations](#limitations)
- [License](#license)

## How it works

The integration watches all media players of Music Assistant.

- **Start:** When you start an Audible audiobook, the integration reads the Kindle position first. If it differs from the playback position, the player jumps to the Kindle position. The jump goes forward or backward.
- **Playback that is already running:** Sometimes Home Assistant restarts, or the integration reloads, while an audiobook plays. The integration then reads the Kindle position and compares it with the last position that the integration wrote for this audiobook. The player jumps only if another device changed the Kindle position in the meantime, for example when you read on your Kindle. If the position is the same as the last write, the player does not jump. A player that starts again after a pause is a new start: the integration reads the Kindle position and the player jumps if it differs.
- **Short dropouts:** If a player shows "unavailable" for a short time during playback and then plays again, the session goes on. The integration does not read the position and does not jump.
- **During playback:** The integration writes the position to the Kindle sync every minute. It writes only if the position changed.
- **Pause, stop or end:** The integration writes the position at once.
- **Groups:** If players play the same queue together, one session writes. The session stays active while at least one player of the group plays. If the player that started the session leaves the group or becomes unavailable, another player of the group takes over. The integration does not read the position again and does not jump again. The integration writes the last position when the last player of the group stops. If the group changes to another audiobook, the integration writes the last position of the first audiobook. It then starts the new audiobook as a new start.
- **If the read fails at the start:** The integration writes nothing until a read works. It tries again every minute while a player plays. When a read works, the player jumps if necessary. Then the integration starts to write. If Amazon has no position for the audiobook yet, the integration starts to write without a jump after some reads.

The integration writes nothing before the start jump is complete. This way, a position from another device is not overwritten.
A Kindle e-reader that shows the e-book converts the audio position into a page.

## Requirements

- Home Assistant **2026.5.4** or newer.
- The **Music Assistant** integration with the **Audible** provider. Home Assistant must be able to play the audiobook through a Music Assistant player.
- The e-book of the audiobook in your Kindle library, with **Read & Listen** (Whispersync for Voice). Without the e-book, no other device shows the position.
- An Amazon account on one of these marketplaces: `amazon.de`, `amazon.com`, `amazon.co.uk`, `amazon.fr`, `amazon.it`, `amazon.es`, `amazon.ca`, `amazon.com.au`, `amazon.co.jp`.

If Home Assistant does not find Music Assistant, the integration loads and does nothing. A repair issue "Music Assistant not found" tells you this.

## Installation

### HACS (recommended)

1. In HACS, search for **Kindle Sync for Music Assistant**.
2. Download the integration.
3. Restart Home Assistant.

### HACS custom repository (fallback)

If the HACS search does not show the integration, do these steps:

1. In HACS, open the menu and select **Custom repositories**.
2. Add `https://github.com/radecke/ha-kindle-sync` with the type **Integration**.
3. Download **Kindle Sync for Music Assistant**.
4. Restart Home Assistant.

### Manual

1. Copy `custom_components/kindle_sync` into your `config/custom_components/` folder.
2. Restart Home Assistant.

## Setup

1. Select **Settings → Devices & services → Add integration → Kindle Sync for Music Assistant**.
2. Choose the Amazon marketplace of your Kindle and Audible account.
3. Open the sign-in link that the dialog shows.
4. Sign in to Amazon in the browser. Use the account of your Kindle library.
5. Wait for the page that Amazon shows after the sign-in. This page shows an error or a blank page. This is expected. Do not close it.
6. Copy the full address of this page from the address bar of the browser. The address contains `openid.oa2.authorization_code`.
7. Paste the address into the field **Redirect URL** and submit.

The integration registers a device with the name "Home Assistant Kindle Sync" in your Amazon account. One entry is possible for each Amazon account.

If the dialog says that the address contains no authorization code, copy the address again. Copy the complete address. If Amazon did not accept the registration, start again with a new sign-in link. The link works only one time.

## Entities

For each entry, the integration adds one diagnostic sensor.

| Entity | Description |
|---|---|
| **Last sync** | The time of the last sync. The attributes show the audiobook (`asin`, `title`), the position in milliseconds (`position_ms`) and the direction (`direction`). |

The direction is `to_kindle` when Home Assistant wrote the position. It is `from_kindle` when the player jumped to the Kindle position.

## Reauthentication

If Amazon does not accept the device any more, **Settings → Devices & services** shows that the integration needs reauthentication. For example, this occurs when you delete the device in your Amazon account. After Amazon refuses the device, the integration sends no more requests until Home Assistant restarts or you sign in again. After a restart, it tries again. If Amazon refuses again, it asks you to sign in again. Open this notice and sign in again, as in the setup. Use the same Amazon account. The integration does not accept another account.

## Remove the integration

1. Select **Settings → Devices & services → Kindle Sync for Music Assistant → ⋮ → Delete**.
2. If you installed the integration with HACS, remove it in HACS.
3. If you installed the integration manually, delete `config/custom_components/kindle_sync`.
4. Restart Home Assistant.

When you delete the entry, the integration removes the device "Home Assistant Kindle Sync" from your Amazon account. If Amazon cannot be reached, the integration writes a log message. Then you can remove the device in your Amazon account.

## Limitations

- The integration uses an **unofficial** Amazon interface. Amazon can change or close it at any time. Then the sync stops.
- The integration adds one **extra device**, "Home Assistant Kindle Sync", to your Amazon account. The device appears in the device list of the account.
- The integration works only for **Audible audiobooks** that play through Music Assistant. It does not work for other audiobooks or for other media players.
- The integration works only with the marketplaces in [Requirements](#requirements).
- Amazon sometimes refuses a read for a short time. Until a read works, the integration does not write the position (see [How it works](#how-it-works)).
- The Kindle sync has no usable time stamp. Thus the integration cannot find which position is newer. A new start always goes to the Kindle position. Playback that the integration takes over after a restart moves only if the Kindle position was changed on another device.
- The integration does not write the position of the e-book. It does not read or write bookmarks or notes.

## License

MIT
