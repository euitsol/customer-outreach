# Calls

Phone anyone from your browser, through your computer's microphone, and keep a log of every call.

## What it is for

The Calls page is a phone inside the CRM. You can call a person you already have, or type any number. The call goes out through your Twilio number, so the other side sees that number, not your own phone.

## How to use it

1. Open **Calls** in the menu. The dial pad is on the right, the call log on the left.
2. **Type a number** with its country code, for example `+1 817 555 0123`. Or **type a name**: matching people with a phone number appear, and you click one.
3. Press **Call**. The first time, your browser asks to use the microphone: choose Allow.
4. You hear it ring. When they pick up, the timer starts. Use **Mute** to silence your microphone and the dial pad to press digits in a phone menu.
5. Press **Hang up** to end the call. Write a short **note** about what was said and save it.

You can also start from a person: open them under [People](/help/people) and press **Call**, or press **Call** at the top of a thread in the [Inbox](/help/inbox).

## When someone calls you

Calls to your Twilio number ring **in the browser** and, if you list them, on **your own phones** at the same time. Whoever answers first gets the caller.

1. Scroll to **When someone calls** at the bottom of the Calls page.
2. Keep **Ring in the browser** ticked. Press **Turn on notifications in this browser** once on each computer, so a pop-up appears even when you are looking at another window.
3. Under **Also ring these phones**, write one number per line with its country code. You can list up to ten.
4. Choose how many seconds everything rings, then **Save**.

When a call comes in, a card appears at the top right of any page of the panel with the caller's name (if they are in the CRM) and **Answer** / **Decline**. After you answer you get **Mute** and **Hang up**. Declining only stops it in your browser; your phones keep ringing.

* Keep the panel open in a browser tab. A closed browser cannot ring.
* On your phones you see the caller's real number.
* If nobody answers in time, the caller hears that nobody is available, and the call is listed as **Missed**.
* Switch off voicemail on the phones you list. A voicemail counts as answering and can take the call before you do.

## The call log

Each row shows who was called, the result, when, who placed it, and the note.

| Result | Meaning |
|---|---|
| Answered (2:15) | They picked up; the call lasted 2 minutes 15 seconds |
| No answer | It rang and nobody picked up |
| Busy | Their line was busy |
| Cancelled | You hung up before they answered |
| Missed | Someone called you and nobody answered |
| Failed | The call could not be connected; the reason is shown under it |

* Click a note to change it, or **Add a note** to write one later.
* The phone button at the end of a row calls that number again.
* **Mine** shows only your calls; **Everyone's** shows the whole team's.
* A call to someone in the CRM also appears on that person's timeline. A number that is not in the CRM is listed as *Unknown number*.

## Good to know

* Use a headset. Laptop speakers can cause an echo for the other person.
* Keep the Calls page open during a call. Closing or leaving the page ends the call; the browser warns you first.
* People marked **Do not contact**, people who opted out of phone calls, and numbers on the [Do not contact](/help/suppression) list cannot be called.
* Calls are not recorded.
* The first time you open the panel after a browser restart, click anywhere on the page: browsers keep a page silent until you have touched it, so the ringtone may not play before that. The notification still appears.
* If the page says *Calling is not set up yet*, ask whoever runs the server: the steps are under [Integrations](/help/integrations).
* If a call fails with a message about the country not being enabled, that country must be ticked in Twilio (Voice > Geo permissions). A Twilio trial account can only call verified numbers.
