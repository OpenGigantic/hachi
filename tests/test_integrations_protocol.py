from hachi.integrations.google.service import GoogleService
from hachi.integrations.notion.service import NotionService
from hachi.integrations.protocol import IntegrationService
from hachi.integrations.slack.service import SlackService


def test_integration_services_share_the_registration_protocol() -> None:
    assert issubclass(GoogleService, IntegrationService)
    assert issubclass(NotionService, IntegrationService)
    assert issubclass(SlackService, IntegrationService)
