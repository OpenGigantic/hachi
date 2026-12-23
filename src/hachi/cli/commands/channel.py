"""Channel command group: run Telegram/WhatsApp bridges to Hachi."""

from __future__ import annotations

import typer
from rich.console import Console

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
    from hachi.channels import CHANNELS, ChannelRouter, InboundMessage, run_polling
    from hachi.channels.runner import GatewaySessionRunner
    from hachi.channels.telegram_setup import (
        load_allowlist,
        looks_like_token,
        parse_allowlist,
        resolve_token,
        save_allowlist,
        save_token,
    )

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

    def show(inbound: InboundMessage) -> None:
        console.print(
            f"[cyan]{inbound.sender_name or inbound.sender_id}[/cyan] "
            f"[dim](id {inbound.sender_id})[/dim]: {inbound.text}"
        )

    def report(stage: str, error: Exception) -> None:
        if stage == "dispatch":
            console.print(f"[yellow]dispatch error:[/yellow] {error}")
        else:
            console.print(f"[yellow]poll error (retrying):[/yellow] {error}")

    try:
        run_polling(adapter, router, interval=poll_interval, on_message=show, on_error=report)
    except KeyboardInterrupt:
        console.print("\n[dim]Stopping Telegram bot...[/dim]")
    finally:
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
    from hachi.channels import CHANNELS, ChannelRouter, InboundMessage
    from hachi.channels.runner import GatewaySessionRunner
    from hachi.channels.whatsapp import WhatsAppWebhookServer
    from hachi.core.config import read_env

    app_secret = read_env("META_WHATSAPP_APP_SECRET") or ""
    twilio_auth_token = read_env("TWILIO_AUTH_TOKEN") or ""
    webhook_url = (read_env("WHATSAPP_WEBHOOK_URL") or "").strip()

    allowlist = {a.strip() for a in allow.split(",") if a.strip()} if allow else set()
    runner = GatewaySessionRunner()
    router = ChannelRouter(runner, allowlist=list(allowlist) if allowlist else None)
    adapter = CHANNELS["whatsapp"].adapter()

    def dispatch(msg: InboundMessage) -> None:
        console.print(
            f"[cyan]{getattr(msg, 'sender_name', None) or getattr(msg, 'sender_id', '?')}[/cyan]:"
            f" {getattr(msg, 'text', '')}"
        )
        try:
            adapter.send(router.dispatch(msg))
        except Exception as exc:
            console.print(f"[red]WhatsApp reply failed:[/red] {exc}")

    server = WhatsAppWebhookServer(
        host=host,
        port=port,
        verify_token=verify_token or "",
        dispatcher=dispatch,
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
        server.serve_forever()
    except KeyboardInterrupt:
        console.print("\n[dim]Stopping WhatsApp webhook server...[/dim]")
    finally:
        server.server_close()
        runner.shutdown()
