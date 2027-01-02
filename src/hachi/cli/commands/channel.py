"""Channel command group: run Telegram/WhatsApp bridges to Hachi."""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

import typer
from rich.console import Console
from rich.markup import escape

from hachi.cli.commands._refused_saves import explaining_refused_saves
from hachi.cli.stop_signals import ignore_repeats, stop_as_with_ctrl_c

if TYPE_CHECKING:
    from hachi.channels import InboundMessage

console = Console()

channel_app = typer.Typer(help="Talk to Hachi from external chat apps (Telegram, WhatsApp, …).")


def _prompt_allowlist() -> list[str]:
    """Ask for the allowed Telegram chat ids until at least one is given.

    BB-193: the router refuses everyone when the allowlist is empty, so setup requires one.
    """
    from hachi.channels.telegram_setup import parse_allowlist

    allowlist = parse_allowlist(typer.prompt("Allowed chat ids", default="", show_default=False))
    while not allowlist:
        console.print("[yellow]Enter at least one chat id.[/yellow] The bot refuses everyone else.")
        allowlist = parse_allowlist(
            typer.prompt("Allowed chat ids", default="", show_default=False)
        )
    return allowlist


def _show(message: InboundMessage) -> None:
    """Print who wrote what. The name and the text are the sender's, so they are escaped."""
    console.print(
        f"[cyan]{escape(message.sender_name or message.sender_id)}[/cyan] "
        f"[dim](id {escape(message.sender_id)})[/dim]: "
        f"{escape(message.text) if message.text else '[dim](not a text message)[/dim]'}"
    )


def _whatsapp_numbers(allow: str) -> set[str]:
    """Return the allowed numbers with and without a plus sign: Twilio sends it, Meta doesn't."""
    numbers = {entry.strip().lstrip("+") for entry in allow.split(",")} - {""}
    return numbers | {f"+{number}" for number in numbers}


@channel_app.command("telegram")
def channel_telegram(
    token: str | None = typer.Option(
        None, "--token", envvar="TELEGRAM_BOT_TOKEN", help="Telegram bot token from @BotFather."
    ),
    allow: str | None = typer.Option(
        None, "--allow", help="Comma-separated Telegram chat ids to restrict access to."
    ),
    poll_interval: float = typer.Option(2.0, "--interval", help="Seconds between polls."),
    setup: bool = typer.Option(
        False,
        "--setup",
        help="Guided one-time setup: paste your bot token + allowlist, stored securely.",
    ),
) -> None:
    """Run a Telegram bot that relays messages to Hachi (one session per chat).

    The bot runs on your machine and uses Telegram long-polling, so it needs no
    deployment and no public URL. Run ``--setup`` once to store your bot token
    in the OS credential vault and pick who's allowed to talk to it.
    """
    from hachi.channels import CHANNELS, ChannelRouter, ChannelTurns, run_polling
    from hachi.channels.runner import GatewaySessionRunner
    from hachi.channels.telegram_setup import (
        load_allowlist,
        looks_like_token,
        parse_allowlist,
        resolve_token,
        save_allowlist,
        save_token,
    )
    from hachi.integrations.messaging.inbox import MessageInbox

    if setup:
        console.print(
            "[bold]Telegram setup[/bold]: create a bot with [cyan]@BotFather[/cyan] "
            "(/newbot) and copy the token it gives you."
        )
        entered = typer.prompt("Paste your bot token", default="", show_default=False).strip()
        if not entered:
            console.print("[red]No token entered. Aborting setup.[/red]")
            raise typer.Exit(2)
        if not looks_like_token(entered):
            console.print(
                "[yellow]Warning:[/yellow] that doesn't look like a bot token "
                "(expected '<digits>:<letters>'). Saving it anyway."
            )
        with explaining_refused_saves(console):
            save_token(entered)
        token = entered

        console.print(
            "\nWho may talk to this bot? Enter your Telegram [cyan]chat id(s)[/cyan], "
            "comma-separated.\nThe bot answers only the ids you list."
        )
        console.print("[dim]Tip: message [cyan]@userinfobot[/cyan] to learn your chat id.[/dim]")
        allowlist_setup = _prompt_allowlist()
        save_allowlist(allowlist_setup)
        console.print(
            f"[green]Saved.[/green] Token stored in the credential vault; "
            f"allowlist: {allowlist_setup}.\n"
        )

    token = resolve_token(token)
    if not token:
        console.print(
            "[red]No bot token.[/red] Run [cyan]hachi channel telegram --setup[/cyan], "
            "or pass --token / set TELEGRAM_BOT_TOKEN (create a bot via @BotFather)."
        )
        raise typer.Exit(2)

    if allow is not None:
        allowlist = parse_allowlist(allow)
    else:
        allowlist = load_allowlist()
    if not allowlist:
        console.print(
            "[yellow]Heads up:[/yellow] no allowlist set, so the bot answers nobody. "
            "Message it, read your chat id in this console, then add it with --setup "
            "or --allow <chat-id>."
        )

    try:
        from hachi.core.config import OnboardingService

        service = OnboardingService()
        if service.needs_setup() or service.needs_provider_key():
            console.print(
                "[yellow]Note:[/yellow] no working LLM provider is configured yet. "
                "Run [cyan]hachi quickstart[/cyan] first, or messages will error."
            )
    except Exception:
        pass

    adapter = CHANNELS["telegram"].adapter(token)
    runner = GatewaySessionRunner()
    router = ChannelRouter(runner, allowlist=allowlist or None)
    console.print("[green]Telegram bot running.[/green] Press Ctrl+C to stop.")

    def report(stage: str, error: Exception) -> None:
        problem = "dispatch error:" if stage == "dispatch" else "poll error (retrying):"
        console.print(f"[yellow]{problem}[/yellow] {escape(str(error))}")

    # The digits before the colon are the bot's public id. Telegram numbers updates per bot.
    inbox = MessageInbox(f"telegram:{token.partition(':')[0]}")
    turns = ChannelTurns(adapter, router, inbox, on_error=partial(report, "dispatch"))
    try:
        stop_as_with_ctrl_c()
        turns.start()
        run_polling(adapter, turns, interval=poll_interval, on_message=_show, on_error=report)
    except KeyboardInterrupt:
        console.print("\n[dim]Stopping Telegram bot...[/dim]")
    finally:
        ignore_repeats()
        turns.stop(runner.interrupt)
        runner.shutdown()


@channel_app.command("whatsapp")
def channel_whatsapp(
    port: int = typer.Option(8080, "--port", help="Local port to bind the webhook server to."),
    host: str = typer.Option("0.0.0.0", "--host", help="Host to bind."),  # noqa: S104
    verify_token: str | None = typer.Option(
        None,
        "--verify-token",
        envvar="META_WHATSAPP_VERIFY_TOKEN",
        help="Webhook verify token to configure in Meta App Dashboard.",
    ),
    allow_unsigned: bool = typer.Option(
        False,
        "--allow-unsigned",
        help="Disable webhook signature verification (unsafe outside local testing).",
    ),
    allow: str | None = typer.Option(
        None,
        "--allow",
        help="Comma-separated sender phone numbers (E.164) to restrict access to.",
    ),
) -> None:
    """Run a WhatsApp webhook receiver that relays inbound messages to Hachi."""
    from hachi.channels import CHANNELS, ChannelRouter, ChannelTurns
    from hachi.channels.runner import GatewaySessionRunner
    from hachi.channels.whatsapp import WhatsAppWebhookServer
    from hachi.core.config import read_env
    from hachi.integrations.messaging.inbox import MessageInbox

    app_secret = read_env("META_WHATSAPP_APP_SECRET") or ""
    twilio_auth_token = read_env("TWILIO_AUTH_TOKEN") or ""
    webhook_url = (read_env("WHATSAPP_WEBHOOK_URL") or "").strip()

    allowlist = _whatsapp_numbers(allow or "")
    runner = GatewaySessionRunner()
    router = ChannelRouter(runner, allowlist=list(allowlist) if allowlist else None)
    adapter = CHANNELS["whatsapp"].adapter()

    def report(error: Exception) -> None:
        console.print(f"[red]WhatsApp reply failed:[/red] {escape(str(error))}")

    number = read_env("META_WHATSAPP_PHONE_ID") or read_env("TWILIO_WHATSAPP_FROM") or ""
    turns = ChannelTurns(adapter, router, MessageInbox(f"whatsapp:{number}"), on_error=report)

    def receive(message: InboundMessage) -> None:
        _show(message)
        if reply := turns.dispatch(message):
            adapter.send(reply)

    server = WhatsAppWebhookServer(
        host=host,
        port=port,
        verify_token=verify_token or "",
        dispatcher=receive,
        allowed_senders=allowlist,
    )
    server.app_secret = app_secret
    server.twilio_auth_token = twilio_auth_token
    server.webhook_url = webhook_url
    server.allow_unsigned = allow_unsigned
    console.print(
        f"[green]WhatsApp webhook server running[/green] on http://{host}:{port}/\n"
        "Configure your Meta App Dashboard webhook URL to point here (path: /)\n"
        f"  Verify token: [bold]{verify_token or '(none)'}[/bold]\n"
        "Press Ctrl+C to stop."
    )
    if not allow_unsigned and not (app_secret or twilio_auth_token):
        console.print(
            "[yellow]Warning:[/yellow] no META_WHATSAPP_APP_SECRET or TWILIO_AUTH_TOKEN set; "
            "inbound POSTs will fail closed with 403 until configured."
        )
    if not allowlist:
        console.print(
            "[yellow]Warning:[/yellow] no --allow list set; "
            "inbound messages will be dropped until allowed E.164 numbers are configured."
        )
    try:
        stop_as_with_ctrl_c()
        turns.start()
        server.serve_forever()
    except KeyboardInterrupt:
        console.print("\n[dim]Stopping WhatsApp webhook server...[/dim]")
    finally:
        ignore_repeats()
        server.server_close()
        turns.stop(runner.interrupt)
        runner.shutdown()


def _parse_id_allowlist(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [entry.strip() for entry in raw.split(",") if entry.strip()]


@channel_app.command("slack")
def channel_slack(
    bot_token: str | None = typer.Option(
        None, "--bot-token", envvar="SLACK_BOT_TOKEN", help="Slack Bot User OAuth token."
    ),
    app_token: str | None = typer.Option(
        None,
        "--app-token",
        envvar="SLACK_APP_TOKEN",
        help="Slack App-Level token with connections:write scope for Socket Mode.",
    ),
    allow: str | None = typer.Option(
        None, "--allow", help="Comma-separated Slack channel ids allowed to talk to Hachi."
    ),
) -> None:
    """Run a Slack Socket Mode bot for two-way chat without a public webhook URL."""
    import asyncio

    from hachi.channels import (
        CHANNELS,
        ChannelRouter,
        ChannelTurns,
        SlackSocketCallbacks,
        SlackSocketClient,
    )
    from hachi.channels.runner import GatewaySessionRunner
    from hachi.integrations.messaging.inbox import MessageInbox
    from hachi.integrations.messaging.slack import SlackSender

    if not bot_token or not app_token:
        console.print(
            "[red]Missing Slack tokens.[/red] Provide --bot-token (SLACK_BOT_TOKEN) and "
            "--app-token (SLACK_APP_TOKEN with connections:write)."
        )
        raise typer.Exit(2)

    allowlist = _parse_id_allowlist(allow)
    if not allowlist:
        console.print(
            "[yellow]Heads up:[/yellow] no --allow channel list set, so the bot answers nobody."
        )

    adapter = CHANNELS["slack"].adapter(SlackSender(bot_token=bot_token))
    runner = GatewaySessionRunner()
    router = ChannelRouter(runner, allowlist=allowlist or None)

    def report(error: Exception) -> None:
        console.print(f"[yellow]Slack Socket Mode error:[/yellow] {escape(str(error))}")

    turns = ChannelTurns(adapter, router, MessageInbox("slack:socket"), on_error=report)
    client = SlackSocketClient(app_token, adapter, turns)
    console.print("[green]Slack Socket Mode bot running.[/green] Press Ctrl+C to stop.")
    try:
        stop_as_with_ctrl_c()
        turns.start()
        asyncio.run(
            client.run_forever(callbacks=SlackSocketCallbacks(on_message=_show, on_error=report))
        )
    except KeyboardInterrupt:
        console.print("\n[dim]Stopping Slack Socket Mode bot...[/dim]")
    finally:
        ignore_repeats()
        turns.stop(runner.interrupt)
        runner.shutdown()


@channel_app.command("discord")
def channel_discord(
    bot_token: str | None = typer.Option(
        None, "--bot-token", envvar="DISCORD_BOT_TOKEN", help="Discord bot token."
    ),
    allow: str | None = typer.Option(
        None, "--allow", help="Comma-separated Discord channel ids allowed to talk to Hachi."
    ),
    intents: int = typer.Option(
        37377,
        "--intents",
        help=(
            "Discord Gateway intent bitmask "
            "(default: GUILDS|GUILD_MESSAGES|DIRECT_MESSAGES|MESSAGE_CONTENT)."
        ),
    ),
) -> None:
    """Run a Discord Gateway WebSocket bot for two-way chat without a public webhook URL."""
    import asyncio

    from hachi.channels import (
        CHANNELS,
        ChannelRouter,
        ChannelTurns,
        DiscordGatewayCallbacks,
        DiscordGatewayClient,
    )
    from hachi.channels.runner import GatewaySessionRunner
    from hachi.integrations.messaging.discord import DiscordSender
    from hachi.integrations.messaging.inbox import MessageInbox

    if not bot_token:
        console.print(
            "[red]Missing Discord bot token.[/red] Provide --bot-token or DISCORD_BOT_TOKEN."
        )
        raise typer.Exit(2)

    allowlist = _parse_id_allowlist(allow)
    if not allowlist:
        console.print(
            "[yellow]Heads up:[/yellow] no --allow channel list set, so the bot answers nobody."
        )

    adapter = CHANNELS["discord"].adapter(DiscordSender(bot_token=bot_token))
    runner = GatewaySessionRunner()
    router = ChannelRouter(runner, allowlist=allowlist or None)

    def report(error: Exception) -> None:
        console.print(f"[yellow]Discord Gateway error:[/yellow] {escape(str(error))}")

    turns = ChannelTurns(adapter, router, MessageInbox("discord:gateway"), on_error=report)
    client = DiscordGatewayClient(bot_token, adapter, turns, intents=intents)
    console.print("[green]Discord Gateway bot running.[/green] Press Ctrl+C to stop.")
    try:
        stop_as_with_ctrl_c()
        turns.start()
        asyncio.run(
            client.run_forever(callbacks=DiscordGatewayCallbacks(on_message=_show, on_error=report))
        )
    except KeyboardInterrupt:
        console.print("\n[dim]Stopping Discord Gateway bot...[/dim]")
    finally:
        ignore_repeats()
        turns.stop(runner.interrupt)
        runner.shutdown()
