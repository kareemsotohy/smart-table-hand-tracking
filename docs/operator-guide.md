# Operator guide: setting up the table on the day

For the person who sets up the smart table before a session. No programming
needed. The hand tracker is an input device for the games: it only follows
fingertips. It does not assess any child, and it records nothing.

## 1. Hardware checklist

- [ ] **Camera above the table**, in the middle, looking straight down (not
      tilted), firmly fixed so it can't move during the session.
- [ ] **The whole projected game is in the camera image**, with a little
      margin around it. Not much more: the less floor and wall in the image,
      the bigger the hands look to the camera.
- [ ] **Lighting:** the room evenly lit, the table not in direct sunlight. The
      hands must be clearly visible.
- [ ] **No projector glare on the camera:** the projector's bright spot
      should not shine into the camera lens or show as a white patch in the
      camera image. Move or angle the camera if it does.
- [ ] **Camera not mirrored:** if the camera has its own app or settings, turn
      off "mirror" / "flip". Left in the room must be left in the picture
      (the calibration takes care of everything else).
- [ ] **Camera plugged into the computer directly** (not through a hub), or
      for a network camera: switched on and on the same network.
- [ ] **Table area set:** if the camera or table moved since last time, ask
      the technical contact to set the table area again.
- [ ] Nothing that looks like a hand (pictures of hands, gloves, mirrors) lies
      on the table.

## 2. Start

1. Switch on the computer, the projector and the camera.
2. Double-click **`start_table.bat`** in the hand tracking folder (the
   technical contact may have made a desktop shortcut that also starts the
   games).
3. A black window checks everything and lists the results. Every line should
   say **OK**. If a line says **FAIL**, it also says what to do; do that,
   then double-click `start_table.bat` again.
4. A **preview window** opens showing the camera picture. Put a hand on the
   table: coloured points appear on the hand.
5. Open the game in the browser (shortcut prepared by the technical contact),
   and click once with the mouse on "Click or press a key to start".

## 3. Calibrate (once per setup, about 1 minute)

Needed the first time, and whenever the camera, the projector or the screen
resolution changed.

1. In the game, press **Ctrl + Alt + C** on the keyboard.
2. A yellow cross appears in the **top-left** corner of the projected picture.
3. Put **one finger** on the cross and keep it still until the ring around it
   is full. Keep all other hands off the table.
4. Do the same at the **top-right**, then **bottom-right**, then
   **bottom-left** cross.
5. "Calibration saved" appears. Done: all games use it.

Made a mistake? Press **Backspace** to redo the last corner, or **Esc** to
cancel and keep the old calibration.

## 4. Two-minute check

Do these before the children come:

- [ ] **The dot follows the finger:** move one finger slowly over the whole
      table. A dot stays right under the fingertip everywhere, also in the
      corners. (If not: calibrate again.)
- [ ] **Hold-to-select works:** rest a finger on a button for about one
      second. A ring fills and the button reacts.
- [ ] **Several hands:** put two or three hands on the table: each gets its
      own dot.
- [ ] **Drag:** in this version, dragging things by pinching is **not**
      available (the tracker can't see a pinch yet). If a game needs dragging,
      tell the technical contact; the check is "drag not available", not a fault.
- [ ] **The hidden corners don't open:** rest a hand in each corner of the
      picture for two seconds. No researcher panel should appear (unless it is
      wanted).

## 5. When something looks wrong

| What you see | What to do |
|---|---|
| A FAIL line in the black window | Do what that line says, then start again |
| No coloured points on hands in the preview | More light; check the camera sees the table; remove glare; restart with `start_table.bat` |
| The dot is next to the finger, not under it | Calibrate again (section 3) |
| The dot shakes | More light; keep the projector's bright spot out of the camera |
| The dot lags behind the finger | Close other programs on the computer; tell the technical contact |
| Nothing happens when resting on a button | Click once on the start screen; rest longer and keep the finger still; only one hand at a time may be in control (lift the others) |
| A box in a corner of the game says "connecting" or "tracker silent" | The tracker stopped: double-click `start_table.bat` again |
| The preview window says DISCONNECTED | The network camera is unreachable: check its power and cable; it reconnects by itself |
| The tracker window closed by itself | The camera was unplugged: plug it in and start again |

**To stop:** click the preview window and press **q** (or close it). Close the
"Smart Table games" window if it is open, and close the browser (Alt + F4 in
full-screen mode).

Problems that don't go away: write down what you saw (a photo of the screen
helps), and give it to the technical contact.
