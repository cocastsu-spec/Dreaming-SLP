"""One explicit local Bot handoff. No provider, parser of payloads, or scheduler."""
import argparse
from pathlib import Path
import time

from .bots import Bots
from .kernel import identifier
from .store import Principal, Rejected, Store, canonical


def _dispatch(bots, args, *, now):
    source, target = identifier(args.sender), identifier(args.recipient)
    rights = {f"bot.manage@bot/{bot}" for bot in (source, target)}
    operator = Principal("human", frozenset(rights))
    if args.action == "link":
        return {"linked":True,"linkIncarnation":bots.connect(operator, source, target)}
    if args.action == "unlink":
        return {"linked":False,"removed":bots.disconnect(operator, source, target)}
    parent, event, payload = (identifier(v) for v in (args.parent_run, args.message_id, args.payload_ref))
    if not now < args.expires <= now + 900:
        raise Rejected("EXPIRED_OR_INVALID")
    # Authorization is set by the local owner, not by the envelope. Recheck
    # both owners and the exact link in the transaction creating the wake.
    with bots.store.transaction() as db:
        if any(Bots._profile(db, bot)["owner"] != operator.subject for bot in (source, target)):
            raise Rejected("SCOPE_DENIED")
        actor = Principal(source, frozenset({f"bot.wake@bot/{target}",f"bot.send@bot/{source}",f"read@run/{parent}"}))
        return bots.wake(actor, target, event, epoch=args.epoch, now=now, expires=args.expires,
                         sender=source, sender_epoch=args.sender_epoch, link_incarnation=args.link_incarnation,
                         parent_run=parent, payload_ref=payload, connection=db)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True, help="existing isolated worker data directory")
    parser.add_argument("--sender", required=True)
    parser.add_argument("--recipient", required=True)
    sub = parser.add_subparsers(dest="action", required=True)
    for command in ("link", "unlink"):
        sub.add_parser(command)
    send = sub.add_parser("send")
    send.add_argument("--parent-run", required=True)
    send.add_argument("--message-id", required=True)
    send.add_argument("--payload-ref", required=True, help="opaque local identifier, not a path or executable")
    send.add_argument("--link-incarnation", required=True, help="link identity issued before preparing this handoff")
    send.add_argument("--sender-epoch", type=int, required=True, help="verified generation of the sender before preparing the envelope")
    send.add_argument("--epoch", type=int, required=True, help="verified generation of the recipient")
    send.add_argument("--expires", type=int, required=True, help="UTC epoch seconds, no more than 15 minutes ahead")
    args = parser.parse_args()
    try:
        path = args.data / "dreaming-slp.sqlite"
        if not path.is_absolute() or not path.is_file() or path.resolve() != path:
            raise Rejected("BOT_STORE_UNAVAILABLE")
        result = _dispatch(Bots(Store(path)), args, now=int(time.time()))
        print(canonical({"ok":True,"result":result}))
    except Rejected as error:
        print(canonical({"ok":False,"error":str(error)}))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
