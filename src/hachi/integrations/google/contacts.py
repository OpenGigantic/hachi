"""Google Contacts service plugin."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from hachi.integrations.google.service import GoogleService
from hachi.integrations.validators import validate_email, validate_phone

if TYPE_CHECKING:
    from collections.abc import Iterator

    from hachi.core.agent import ToolRegistry


def _contact_summary(person: dict[str, Any]) -> dict[str, Any]:
    """Return the resource name, display name, emails, and phones of one contact."""
    person_names = person.get("names", [])
    return {
        "resourceName": person.get("resourceName", ""),
        "name": person_names[0].get("displayName") if person_names else "Unknown",
        "emails": [e.get("value") for e in person.get("emailAddresses", [])],
        "phones": [p.get("value") for p in person.get("phoneNumbers", [])],
    }


class ContactsService(GoogleService):
    """Google Contacts integration (the identity layer).

    Provides autonomous resolution of names to emails/phone numbers.
    """

    @property
    def required_scopes(self) -> list[str]:
        return ["https://www.googleapis.com/auth/contacts"]

    def _connections(self) -> Iterator[dict[str, Any]]:
        """Yield every contact, one page of at most 1,000 at a time."""
        params: dict[str, Any] = {
            "personFields": "names,emailAddresses,phoneNumbers",
            "pageSize": 1000,
        }
        while True:
            response = self.client.get(
                "https://people.googleapis.com/v1/people/me/connections", params=dict(params)
            )
            yield from response.get("connections", [])
            token = response.get("nextPageToken")
            if not token:
                return
            params["pageToken"] = token

    def search_contact(self, name: str) -> str:
        """Search all contacts by display name substring, ignoring case."""
        search_lower = name.lower()
        matches: list[dict[str, Any]] = []
        note = ""
        try:
            for person in self._connections():
                names = [n.get("displayName", "").lower() for n in person.get("names", [])]
                if any(search_lower in shown for shown in names):
                    matches.append(_contact_summary(person))
        except Exception as e:  # noqa: BLE001 - the tool reports the failure to the model
            if not matches:
                return f"Failed to search Google Contacts: {e!s}"
            note = f"\n[The search stopped early, so there may be more: {e!s}]"
        if not matches:
            return f"No contacts found matching '{name}'."
        found = json.dumps(matches, indent=2)
        return f"Found {len(matches)} match(es) for '{name}':\n{found}{note}"

    def create_contact(self, name: str, email: str) -> str:
        """Create a new Google Contact after validating the email address."""
        # UC-CONTACT-001: validate email before touching the API
        ok_email, email_result = validate_email(email)
        if not ok_email:
            return f"Invalid email address: {email_result}"

        try:
            body = {
                "names": [{"givenName": name}],
                "emailAddresses": [{"value": email_result}],
            }
            self.client.post(
                "https://people.googleapis.com/v1/people:createContact", json_data=body
            )
            return f"Successfully saved new contact: {name} ({email_result})."
        except Exception as e:  # noqa: BLE001 - the tool reports the failure to the model
            return f"Failed to create Google Contact: {e!s}"

    def update_contact(
        self,
        resourceName: str,  # noqa: N803 - the tool schema names it resourceName
        phone: str | None = None,
        email: str | None = None,
    ) -> str:
        """Update an existing Google Contact after validating any supplied values."""
        # UC-CONTACT-001: validate before touching the API
        if email is not None:
            ok_email, email_result = validate_email(email)
            if not ok_email:
                return f"Invalid email address: {email_result}"
            email = email_result

        if phone is not None:
            ok_phone, phone_result = validate_phone(phone)
            if not ok_phone:
                return f"Invalid phone number: {phone_result}"
            phone = phone_result

        try:
            # 1. Fetch existing contact to get the required etag
            person = self.client.get(
                f"https://people.googleapis.com/v1/{resourceName}"
                "?personFields=names,emailAddresses,phoneNumbers"
            )

            update_fields = []
            # 2. Append new data
            if phone:
                phones = person.get("phoneNumbers", [])
                phones.append({"value": phone})
                person["phoneNumbers"] = phones
                update_fields.append("phoneNumbers")

            if email:
                emails = person.get("emailAddresses", [])
                emails.append({"value": email})
                person["emailAddresses"] = emails
                update_fields.append("emailAddresses")

            if not update_fields:
                return "No updates provided."

            # 3. Send the PATCH request
            fields_str = ",".join(update_fields)
            self.client.patch(
                f"https://people.googleapis.com/v1/{resourceName}"
                f":updateContact?updatePersonFields={fields_str}",
                json_data=person,
            )
            return "Successfully updated contact."
        except Exception as e:  # noqa: BLE001 - the tool reports the failure to the model
            return f"Failed to update Google Contact: {e!s}"

    def list_contacts(self, max_results: int = 50) -> str:
        """List saved Google Contacts up to *max_results* entries."""
        try:
            matches: list[dict[str, Any]] = []
            page_token: str | None = None
            while len(matches) < max_results:
                batch_size = min(max_results - len(matches), 1000)
                url = (
                    f"https://people.googleapis.com/v1/people/me/connections"
                    f"?personFields=names,emailAddresses,phoneNumbers&pageSize={batch_size}"
                )
                if page_token:
                    url += f"&pageToken={page_token}"
                response = self.client.get(url)
                matches.extend(
                    _contact_summary(person) for person in response.get("connections", [])
                )
                page_token = response.get("nextPageToken")
                if not page_token:
                    break

            if not matches:
                return "No contacts found."

            return f"Found {len(matches)} contacts:\n{json.dumps(matches, indent=2)}"
        except Exception as e:  # noqa: BLE001 - the tool reports the failure to the model
            return f"Failed to list Google Contacts: {e!s}"

    def delete_contact(
        self,
        resourceName: str,  # noqa: N803 - the tool schema names it resourceName
    ) -> str:
        """Permanently delete a Google Contact after explicit approval.

        UC-CONTACT-002: the action is gated behind ``require_approval`` so that
        a single conversational instruction cannot silently destroy contact data.
        """
        ok, reason = self.require_approval(
            action="delete_contact",
            summary=f"Delete contact {resourceName}",
            detail=(
                f"Permanently removes the Google Contact with resource name "
                f"'{resourceName}'. This cannot be undone."
            ),
        )
        if not ok:
            return f"⛔ Action not approved: {reason}"

        try:
            self.client.delete(f"https://people.googleapis.com/v1/{resourceName}:deleteContact")
            return f"Successfully deleted contact: {resourceName}"
        except Exception as e:  # noqa: BLE001 - the tool reports the failure to the model
            return f"Failed to delete Google Contact: {e!s}"

    def register_tools(self, registry: ToolRegistry) -> None:
        """Mount the contact tools."""
        registry.register(
            {
                "name": "google_search_contact",
                "description": "Fuzzy search the user's Google Contacts to find someone's exact "
                "email address or phone number. ALWAYS use this if the user asks you to email "
                "someone but doesn't provide the email.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": "The name or partial name of the person to search for.",
                        }
                    },
                    "required": ["name"],
                },
            },
            self.search_contact,
        )

        registry.register(
            {
                "name": "google_create_contact",
                "description": "Autonomously save a new contact to the user's Google Contacts.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "description": "The full name of the contact."},
                        "email": {
                            "type": "string",
                            "description": "The email address to associate with them.",
                        },
                    },
                    "required": ["name", "email"],
                },
            },
            self.create_contact,
        )

        registry.register(
            {
                "name": "google_update_contact",
                "description": "Update an existing Google Contact with a new phone number or "
                "email.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "resourceName": {
                            "type": "string",
                            "description": "The resourceName of the contact (e.g. people/c123456). "
                            "Fetch this first using google_search_contact.",
                        },
                        "phone": {"type": "string", "description": "New phone number to add."},
                        "email": {"type": "string", "description": "New email address to add."},
                    },
                    "required": ["resourceName"],
                },
            },
            self.update_contact,
        )

        registry.register(
            {
                "name": "google_list_contacts",
                "description": "Fetch a list of all saved Google Contacts. Use this when the user "
                "asks 'fetch my contacts' or 'who is in my contacts'.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "max_results": {
                            "type": "integer",
                            "description": "Maximum number of contacts to return (default: 50)",
                        }
                    },
                },
            },
            self.list_contacts,
        )

        registry.register(
            {
                "name": "google_delete_contact",
                "description": "DANGER: Permanently delete a Google Contact. "
                "This action requires explicit approval before it is executed.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "resourceName": {
                            "type": "string",
                            "description": "The resourceName of the contact to delete "
                            "(e.g. people/c123456).",
                        }
                    },
                    "required": ["resourceName"],
                },
            },
            self.delete_contact,
        )
