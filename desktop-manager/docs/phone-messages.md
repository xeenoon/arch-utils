# Phone messages

New unread SMS texts from your selected phone appear at the bottom right of the desktop without taking keyboard focus. Click **Copy code** on a verification message, then paste into the active app. The button appears for a single clearly labelled 4–8 digit code, including codes split into two groups of three. The desktop never pastes or submits it for you.

## Pair once

1. Install `kdeconnect` on the desktop and KDE Connect on Android. Pair them on the same trusted network. To open KDE Connect from Waybar, enable **Phone** in **Settings → UI/UX**, apply the change and right-click the button.
2. Enable **SMS** for this computer on both devices. Grant the Android permissions that KDE Connect requires if you want SMS access. The plugin can also send texts, although Desktop Manager only reads them. Keep the phone reachable and allow KDE Connect to run in the background.
3. If you have multiple devices, put the matching IDs from `kdeconnect-cli -a` in `~/.config/desktop-manager/phone-id` and `~/.config/desktop-manager/tablet-id`, one ID per file. Reload Sway after changing the selection. With one reachable paired device and neither file present, that device is used for Phone.
4. To avoid a second alert from Android notification mirroring, exclude your SMS app from KDE Connect’s **Notification sync** app list. Leave other apps enabled if you want their regular notifications. This filter may also hide mirrored RCS messages from the excluded app.

## What appears

- The background listener shows new text from **Phone** only. Ordinary cards close after 12 seconds and cards with a code close after 30 seconds. Click **×** to dismiss one immediately. Cards stay hidden if Dunst is paused, unavailable or slow to respond. The listener exits with its Wayland display.
- Open **Phone** or **Tablet** to see up to 12 recent SMS conversations on that device. Each preview shows the latest text, including sent messages. Each device needs its own SMS support and permission. A Wi-Fi tablet without an SMS inbox cannot show the phone’s SMS.
- The SMS plugin does not provide WhatsApp, Signal or RCS chat history. Android notification mirroring can show separate notifications for those apps. Desktop Manager never runs the actions attached to a mirrored notification.
- If previews are empty, check pairing, the SMS plugin on both ends and Android permissions. If alerts are missing, also check that Dunst is unpaused and the device clocks agree. Devices that do not send live SMS updates may still return previews when you open the panel.

## Privacy

Anyone viewing the unlocked desktop or a screen share can see these previews. Disable the SMS plugin in KDE Connect to stop both live previews and access to recent messages.

The background listener makes a zero-message request to enable live updates. Opening the panel separately requests the latest message in each conversation from KDE Connect. Desktop Manager keeps its previews in memory only while the panel is open. KDE Connect manages its own message cache. The listener ignores duplicates, outgoing messages and old history. It does not request attachments or write message text or codes to a file, a command line or a notification history.

**Copy code** passes the digits to `wl-copy` through standard input and marks the selection sensitive. [Win+V skips sensitive selections](../clipboard/README.md#capture-and-privacy). The clipboard owner exits after about a minute or when you replace the selection. The deadline still applies if the popup process exits. Other clipboard managers and automatic device sharing can keep independent copies. Disable automatic clipboard sharing or password sharing in KDE Connect on each paired device if you want copied codes to stay local.
