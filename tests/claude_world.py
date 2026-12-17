"""A pretend Claude service for scheduler tests.

It follows what was measured in December 2026, not what UsageLoop
calculates: a window opens with the first accepted message, the reply knows
about it at once, and the free report catches up later. It keeps its own ledger
of every message, so a test can count what was really sent.
"""

from sentinel.agy import Bucket
from sentinel.agy_trigger import AgyBlocked as Blocked
from sentinel.claude_cli import ClaudeReading, NotStarted, StartResult

HOUR = 3600


class Service:
    """What Claude knows. Runs on true time, whatever the computer's clock says."""

    def __init__(self, true_time, *, lag=66, step=600):
        self.time, self.lag, self.step = true_time, lag, step
        self.windows = []      # (opened, reset)
        self.ledger = []       # (when, who, outcome)
        self.week_used, self.week_ends = 0.0, true_time + 7 * 24 * HOUR
        # credits: can pay right now. switch: turned on in settings. reload: auto-reload buys more.
        self.credits, self.charged = False, 0
        self.switch, self.reload, self.warns = False, False, False
        #: What if Anthropic billed tool messages to credits while allowance is left.
        self.bill_tools = False
        self.five_hour_limit = True

    def current(self, when=None):
        when = self.time if when is None else when
        opened, reset = self.windows[-1] if self.windows else (None, None)
        return reset if opened is not None and opened <= when < reset else None

    def message(self, who, *, cost=0.1):
        """One accepted message. Returns the window it counts against."""
        self.roll_week()
        can_pay = self.credits or (self.switch and self.reload)
        if self.week_used >= 100 and not can_pay:
            self.ledger.append((self.time, who, "rejected"))
            return None
        if can_pay and (self.week_used >= 100 or (self.bill_tools and who == "usageloop")):
            self.charged += 1
            self.credits = True
        if self.current() is None:
            mark = self.time // self.step * self.step
            self.windows.append((self.time, mark + 5 * HOUR))
        self.week_used = min(100.0, self.week_used + cost)
        self.ledger.append((self.time, who, "accepted"))
        return self.current()

    def roll_week(self):
        while self.time >= self.week_ends:
            self.week_ends += 7 * 24 * HOUR
            self.week_used = 0.0

    def report(self):
        """The free report. It can be behind by ``lag`` seconds, but an ended window is gone at once."""
        self.roll_week()
        reset = self.current(self.time - self.lag)
        return reset if reset is not None and self.time < reset else None

    def sent_by(self, who):
        return [when for when, sender, outcome in self.ledger if sender == who and outcome == "accepted"]


class Computer:
    """One PC with Claude Code signed in. Its clock can be wrong."""

    def __init__(self, service, *, drift=0.0, account="a" * 64):
        self.service, self.drift, self.account_tag = service, drift, account
        self.expected_account = ""
        self.offline = self.signed_out = False
        self.trusted, self.behaviour = True, "reply"
        self.last_reading, self.version, self.reads = None, "2.1.348", 0
        self.credits_seen = None

    # What the runner calls for time.
    def clock(self):
        return self.service.time + self.drift

    def sleep(self, seconds):
        self.service.time += seconds

    # What ClaudeCli does.
    def check_publisher(self):
        if not self.trusted:
            raise Blocked("runtime_untrusted")

    def read(self):
        self.reads += 1
        if self.signed_out:
            raise Blocked("sign_in_required")
        if self.expected_account and self.expected_account != self.account_tag:
            raise Blocked("account_changed")
        if self.offline:
            raise Blocked("usage_unavailable")
        self.service.time += 2
        reset = self.service.report()
        weekly = Bucket("weekly", 100 - self.service.week_used, self.service.week_ends, "Claude")
        five = (Bucket("5h", 100.0 if reset is None else 99.0, reset, "Claude"),) if self.service.five_hour_limit else ()
        credits = self.service.credits if self.credits_seen is None else self.credits_seen
        self.last_reading = ClaudeReading((*five, weekly), self.clock(), "pro", self.account_tag, credits)
        return self.last_reading

    def start(self, on_request_starting):
        self.check_publisher()
        on_request_starting()
        submitted = self.clock()
        self.service.time += 2
        if self.behaviour == "crash_before_send":
            raise SystemExit("power cut")
        if self.behaviour == "lost":
            raise Blocked("timed_out")
        if self.behaviour == "refused":
            return StartResult(False, submitted, refused="start_refused")
        if self.behaviour == "not_started":
            raise NotStarted("claude.exe")
        charged = self.service.charged
        reset = self.service.message("usageloop")
        paid = self.service.charged > charged
        switch = self.service.switch if self.service.warns else None
        if self.behaviour == "timeout":
            raise Blocked("timed_out")
        if self.behaviour == "crash_after_send":
            raise SystemExit("power cut")
        if reset is None:
            return StartResult(False, submitted, refused="start_refused")
        return StartResult(True, submitted, None if self.behaviour == "silent" else float(reset), paid, credits_on=switch)
