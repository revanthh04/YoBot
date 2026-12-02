# Reminder fixes and remaining hosting limitation

The reported request "and remind me at 2pm ..." bypassed the old direct parser
because it only recognized messages beginning with "remind me". The AI could
then claim success without a tool write. Follow-up prefixes now use the same
deterministic save path, and model-routed reminder confirmations are replaced
with the actual database write receipt. A missing receipt cannot confirm
creation. A model error after a successful save returns the receipt rather than
retrying the action.

This applies to all authorized users, including Revanth and Aishwarya. Regression
tests create the exact follow-up for two identities, advance to its due time,
and verify both messages target their own Telegram chats exactly once in a
successful uninterrupted run.

A reminder request without a time keeps its subject for ten minutes. A reply such as `morning 7` or `7:15 in the evening` completes the pending request for that user. The reply reports the saved time. YoBot consumes the pending request before inserting the reminder and restores it when the time is invalid. A repeated Telegram update returns its existing receipt. If an unscheduled draft has expired, use `/remind` to inspect saved reminders.

## Delivery and recovery on the improvement branch

Before sending a due occurrence, the scheduler claims its row in SQLite. The claim must match the user, reminder ID, scheduled time and previous state. In owner Sheets mode, the scheduler also verifies the claim in the recovery workbook. In local vault mode it saves the claim to the vault. In guest Sheets mode, the guest's SQLite row is authoritative. This does not give guests recovery across host replacement.

| Outcome | Scheduler behavior |
| --- | --- |
| Telegram confirms delivery | Record the delivery time. Close a one-time reminder or schedule the next recurrence. A concurrent stop or deletion wins. |
| Telegram explicitly rate-limits a send | Defer that occurrence until the specified delay (at least one scheduler interval). The running reminder job also waits before sending other due alerts. Allow one retry. The retry time is saved on the row. |
| Telegram rejects the message, or rate-limits the retry | Record a rejected delivery and pause the reminder. |
| Telegram times out, the process stops mid-send, or the receipt cannot be saved | A recovered hold means delivery is uncertain. Skip automatic replay of that occurrence. A recurring schedule with an uncertain outcome also pauses for review. |
| The pre-send backup cannot be verified | Skip the send. A subsequent poll can retry the claim while the local process has the unsent row. |

Use `/remind history` in the recipient's private chat to review recent deliveries. Check the actual chat before setting a replacement for a paused reminder. There is a small window between persisting the hold and contacting Telegram when interruption can cause a missed notification. The prior release cannot interpret the new paused or deferred states after rollback. Inspect delivery history before rollback and record any pending retry that needs review. The existing SQLite columns and hidden Sheets snapshot format remain compatible.

SQLite and its local vault alone can disappear on a free host. The bot warns users whose reminders lack owner Sheets recovery or a configured persistent disk. The available records cannot establish what happened to an individual reminder from a previous deployment.

After a successful durable Sheets recovery, pending overdue reminders are kept
for catch-up delivery. Messages delayed by more than 90 seconds show their
original scheduled time. With the old ephemeral snapshot, startup still closes
historical overdue reminders to prevent repeated unwanted alerts. A paid
persistent disk installation can opt into catch-up only after setting
YOBOT_DATA_DIR to the persistent mount and YOBOT_PERSISTENT_DISK=true.

Neither SQLite nor Sheets solves free-host sleep or downtime. Even with durable
records, an offline bot cannot deliver at the scheduled minute. Delivery can
catch up after recovery; it is not an uptime guarantee. A provider acknowledgement and a local or cloud receipt are separate operations. A paused delivery requires review.

## Guest reminder storage

Guest reminders live in the guest's SQLite records. Before replacing a host with ephemeral storage, verify which records need to be preserved. See [release and recovery](ROADMAP.md#release-and-recovery) and [personal Google account setup](GOOGLE_MULTIUSER_SETUP.md).
