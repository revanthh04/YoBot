# YoBot reliability release

## Conversation and reminders

A standalone greeting can be answered locally during a model outage. When a reminder is waiting for a time, a reply such as `morning 7` schedules the original subject for the next 7 AM in the configured time zone. Repeated Telegram updates reuse the saved result. The optional OpenAI conversation route respects rate limits and can recover after the cooldown.

In a private chat, `/remind history` shows reminder delivery outcomes. An uncertain Telegram acknowledgement pauses the occurrence for review. The daily check-in status and weekly summary use the stored workflow. Repeating the same explicit setup returns the saved schedule.

## Release and recovery

1. Run `python test_suite.py` with the project dependencies. The offline suite uses synthetic data, temporary databases and simulated external services.
2. Read the running service's health endpoint. Record its revision and check owner storage readiness and pending saves.
3. Verify guest data separately before replacing an instance with ephemeral storage. Owner recovery covers the shared check-in. Guests with a connected Google account can use `/syncsheets` to export supported personal tables. Conversation history and drafts need separate preservation.
4. Run one production bot instance. After release, compare the live revision with the expected commit and inspect startup, storage and Telegram delivery status.
5. Review uncertain deliveries before retrying or rolling back. Restoring an older application version cannot reverse an external message that already arrived.

## Next work

Verify durable incoming webhook handling across process interruptions. Exercise private guest recovery before host replacement. Measure routing accuracy and response time on synthetic compound requests and follow-ups.
