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

## The call log

Each row shows who was called, the result, when, who placed it, and the note.

| Result | Meaning |
|---|---|
| Answered (2:15) | They picked up; the call lasted 2 minutes 15 seconds |
| No answer | It rang and nobody picked up |
| Busy | Their line was busy |
| Cancelled | You hung up before they answered |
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
* If the page says *Calling is not set up yet*, ask whoever runs the server: the steps are under [Integrations](/help/integrations).
* If a call fails with a message about the country not being enabled, that country must be ticked in Twilio (Voice > Geo permissions). A Twilio trial account can only call verified numbers.
