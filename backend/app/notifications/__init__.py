"""Notification engine.

  producers  -> look at the user's data and create NotificationEvents (deduplicated by key)
  dispatcher -> applies the user's preferences / quiet hours, delivers through a channel, retries, cleans up
  channels   -> how a notification reaches a device (Web Push today; another channel can be added)
  followups  -> sent emails still waiting for an answer (reminders; the opt-in automatic send is services/auto_followup.py)
  engine     -> the scheduled tick that runs producers then the dispatcher for every active member

To add a notification category: write a producer function and decorate it with
`@producers.register(layer, enabled_attr)`. Nothing else needs to change.
"""
