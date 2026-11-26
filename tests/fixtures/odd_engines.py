"""Custom engines that misbehave, for routing's guards. Importing this module prints."""
from warden.engines import Decision

print("odd_engines: imported")  # must land on stderr, never the stdio transport


class Noisy:
    name, summary = "noisy", "prints everywhere"

    def validate(self, options):
        print("noisy: validate")
        return dict(options)

    def available(self, options):
        print("noisy: available")
        return True, "ok"

    def rank(self, task, entries, options):
        print("noisy: rank")
        return Decision([(1.0, e) for e in entries] * 2)  # every entry twice


class ValidateRaisesType(Noisy):
    def validate(self, options):
        raise TypeError("broken validate")


class ValidateReturnsList(Noisy):
    def validate(self, options):
        return []


class NoValidate:
    name, summary = "novalidate", "no validate method"

    def available(self, options):
        return True, "ok"

    def rank(self, task, entries, options):
        return Decision([(1.0, e) for e in entries])


class ExitsInRank(Noisy):
    def rank(self, task, entries, options):
        raise SystemExit(3)
