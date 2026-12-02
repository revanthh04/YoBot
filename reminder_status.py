"""Delivery states shared by the scheduler, recovery snapshots and dashboards."""

# The existing SQLite field and recovery snapshots store integer values.
# Old rows use 0 and 1. Older releases skip all newly held delivery states.
PENDING, CLOSED, UNCERTAIN, REJECTED, RETRY_DUE = range(5)


def delivery_description(state, last_delivery, recurring):
    if state == UNCERTAIN:
        return "delivery uncertain — automatic sends paused"
    if state == REJECTED:
        return "delivery rejected — automatic sends paused"
    if state == RETRY_DUE:
        return "pending rate-limit retry"
    if state == CLOSED:
        if recurring:
            return "recurring reminder stopped"
        return "delivered" if last_delivery else "closed without a delivery record"
    return "pending"
