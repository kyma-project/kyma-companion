import re
from typing import Any, Protocol, cast

import phonenumbers

from utils.config import DataSanitizationConfig
from utils.singleton_meta import SingletonMeta

DEFAULT_SENSITIVE_RESOURCES = [
    "Deployment",
    "DeploymentList",
    "Pod",
    "PodList",
    "StatefulSet",
    "StatefulSetList",
    "DaemonSet",
    "DaemonSetList",
    "Job",
    "JobList",
    "CronJob",
    "CronJobList",
]

# List of sensitive environment variable names to remove
DEFAULT_SENSITIVE_ENV_VARS = [
    "TOKEN",
    "SECRET",
    "PASSWORD",
    "PASS",
    "KEY",
    "AUTH",
    "USERNAME",
    "USER_NAME",
    "CLIENT_ID",
    "CLIENT_SECRET",
]

# Fields that typically contain sensitive data
DEFAULT_SENSITIVE_FIELD_NAMES = [
    "password",
    "secret",
    "token",
    "key",
    "cert",
    "credential",
    "private",
    "auth",
    "username",
    "user_name",
    "firstname",
    "first_name",
    "lastname",
    "last_name",
    "client_id",
    "client_secret",
]

# default fields to exclude from sanitization
DEFAULT_SENSITIVE_FIELD_TO_EXCLUDE = [
    "secretName",
    "authorizers",
]

# default_regex
DEFAULT_REGEX_PATTERNS = [
    r"(?i)(password|passwd|pwd)\s*[=:]\s*[^\s\n]+",  # Passwords
    r"(?i)(api[_-]?key|apikey)\s*[=:]\s*[^\s\n]+",  # API keys
    r"(?i)(secret[_-]?key|secretkey)\s*[=:]\s*[^\s\n]+",  # Secret keys
    r"(?i)(access[_-]?token|accesstoken)\s*[=:]\s*[^\s\n]+",  # Access tokens
    r"\b(Bearer|Token|Key)(?:\s+token)?\s*[:=]?\s*([^\s\n]+)",  # tokens
    r"(?i)(authorization:\s*basic\s+)[a-zA-Z0-9+/=]+",  # Basic auth
    r"(?i)(auth:\s*basic\s+)[a-zA-Z0-9+/=]+",  # Basic auth
    r"(?i)(username|user)\s*[=:]\s*[^\s\n]+",  # Usernames
    r"(?i)(user_name)\s*[=:]\s*[^\s\n]+",  # Usernames
]

_RE_EMAIL = re.compile(
    r"\b[a-z0-9!#$%&'*+\/=?^_`{|}~-]"
    r"(?:[\.a-z0-9!#$%&'*+\/=?^_`{|}~-]{0,62}[a-z0-9!#$%&'*+\/=?^_`{|}~-])?"
    r"(?:@|\sat\s)"
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:(?:\.|\sdot\s)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+\b",
    re.IGNORECASE,
)

_RE_SSN = re.compile(
    r"\b([0-9]{3})[- .]([0-9]{2})[- .]([0-9]{4})\b",
)

# Matches Visa, MasterCard (including 2-series), Amex, Diners, Discover, JCB.
# Word boundaries prevent matching inside longer digit sequences.
_RE_CREDIT_CARD = re.compile(
    r"\b(?:4[0-9]{12}(?:[0-9]{3})?"
    r"|(?:5[1-5][0-9]{2}|222[1-9]|22[3-9][0-9]|2[3-6][0-9]{2}|27[01][0-9]|2720)[0-9]{12}"
    r"|3[47][0-9]{13}"
    r"|3(?:0[0-5]|[68][0-9])[0-9]{11}"
    r"|6(?:011|5[0-9]{2})[0-9]{12}"
    r"|(?:2131|1800|35\d{3})\d{11})\b",
)

# GB postcodes only.
# \b anchors prevent matching inside base64 or other dense alphanumeric strings.
_RE_GB_POSTCODE = re.compile(
    r"""\b(
        (?:[gG][iI][rR] {0,}0[aA]{2})|
        (?:(?:[aA][sS][cC][nN]|[sS][tT][hH][lL]|[tT][dD][cC][uU]|[bB][bB][nN][dD]|
              [bB][iI][qQ][qQ]|[fF][iI][qQ][qQ]|[pP][cC][rR][nN]|[sS][iI][qQ][qQ]|
              [iT][kK][cC][aA])\ {0,}1[zZ]{2})|
        (?:(?:KY[0-9]|MSR|VG|AI)[ -]{0,}[0-9]{4})|
        (?:[Bb][Ff][Pp][Oo]\ {0,}[0-9]{1,4})|
        (?:(?:(?:[Ww][Cc][0-9][abehmnprvwxyABEHMNPRVWXY])|
              (?:[Ee][Cc][1-4][abehmnprvwxyABEHMNPRVWXY])|
              (?:[Nn][Ww]1[Ww])|(?:[Ss][Ee]1[Pp])|
              (?:[Ss][Ww]1[abehmnprvwxyABEHMNPRVWXY])|
              (?:[EeNnWw]1[a-hjkpstuwA-HJKPSTUW])|
              (?:[BbEeGgLlMmNnSsWw][0-9][0-9]?)|
              (?:[a-pr-uwyzA-PR-UWYZ][a-hk-yxA-HK-XY][0-9][0-9]?))
            \ {0,}[0-9][abd-hjlnp-uw-zABD-HJLNP-UW-Z]{2})
    )\b""",
    re.VERBOSE,
)

_RE_TWITTER = re.compile(
    r"(?<!\w)@((?!((admin)|(twitter)))[a-z0-9_]){2,15}\b",
    re.IGNORECASE,
)

_PHONE_REGIONS = ("US", "GB", "DE", "FR", "IN", "CA", "BR")
_LUHN_DOUBLE_THRESHOLD = 9


def _luhn_valid(digits: str) -> bool:
    """Return True if the digit string passes the Luhn checksum."""
    total = 0
    for i, d in enumerate(reversed(digits)):
        n = int(d)
        if i % 2 == 1:
            n *= 2
            if n > _LUHN_DOUBLE_THRESHOLD:
                n -= _LUHN_DOUBLE_THRESHOLD
        total += n
    return total % 10 == 0


def redact_pii(text: str) -> str:
    """Replace PII in text with typed placeholder tokens.

    Detects and replaces email, SSN, credit card, phone, GB postcode, and Twitter handles
    with typed placeholder tokens (e.g. {{EMAIL}}, {{PHONE}}).
    """
    text = _RE_EMAIL.sub("{{EMAIL}}", text)

    text = _RE_SSN.sub("{{SOCIAL_SECURITY_NUMBER}}", text)

    def _replace_card(m: re.Match) -> str:
        digits = re.sub(r"\D", "", m.group(0))
        if _luhn_valid(digits):
            return "{{CREDIT_CARD}}"
        return str(m.group(0))

    text = _RE_CREDIT_CARD.sub(_replace_card, text)

    text = _RE_GB_POSTCODE.sub("{{POSTCODE}}", text)

    text = _RE_TWITTER.sub("{{TWITTER}}", text)

    # Collect all phone spans across all regions (text has already had other PII
    # replaced above), then replace in a single reverse-sorted pass so earlier
    # offsets stay valid.
    spans: list[tuple[int, int]] = []
    for region in _PHONE_REGIONS:
        for match in phonenumbers.PhoneNumberMatcher(text, region):
            spans.append((match.start, match.end))
    # Remove duplicates and sort descending so replacements don't shift offsets.
    for start, end in sorted(set(spans), reverse=True):
        text = text[:start] + "{{PHONE}}" + text[end:]

    return text


REDACTED_VALUE = "[REDACTED]"
SECRET_LIST_KIND_NAME = "SecretList"
SECRET_KIND_NAME = "Secret"


class IDataSanitizer(Protocol):
    """A protocol for a data sanitizer."""

    def sanitize(self, data: str | dict | list[dict]) -> dict | list[dict] | Any:
        """Sanitize the data by removing sensitive information."""


class DataSanitizer(metaclass=SingletonMeta):
    """Implementation of the data sanitizer that processes input dictionaries."""

    def __init__(self, config: DataSanitizationConfig | None = None):
        self.config = config or DataSanitizationConfig(
            resources_to_sanitize=DEFAULT_SENSITIVE_RESOURCES,
            sensitive_env_vars=DEFAULT_SENSITIVE_ENV_VARS,
            sensitive_field_names=DEFAULT_SENSITIVE_FIELD_NAMES,
            sensitive_field_to_exclude=DEFAULT_SENSITIVE_FIELD_TO_EXCLUDE,
            regex_patterns=DEFAULT_REGEX_PATTERNS,
        )

    def sanitize(self, data: str | dict | list[dict]) -> dict | list[dict] | Any:
        """Sanitize the data by removing sensitive information."""
        if isinstance(data, str):
            return self._sanitize_raw_string_data(data)
        elif isinstance(data, list):
            return [
                (self._sanitize_raw_string_data(obj) if isinstance(obj, str) else self._sanitize_object(obj))
                for obj in data
            ]
        elif isinstance(data, dict):
            return self._sanitize_object(data)
        raise ValueError("Data must be a string or list or dictionary.")

    def _sanitize_raw_string_data(self, raw_text: str, replacement_text: str = "{{REDACTED}}") -> str:
        """Sanitize raw string data by replacing PII and credentials."""
        # Handle quoted and space-separated shell values before credential regexes
        # can partially replace their flag names or split a quoted value.
        sensitive_names = (self.config.sensitive_env_vars or []) + (self.config.sensitive_field_names or [])
        raw_text = self._sanitize_shell_arguments(raw_text, sensitive_names)
        # First pass: PII patterns (email, SSN, credit card, phone, postcode, Twitter)
        sanitized_text = redact_pii(raw_text)

        # Second pass: credential patterns (passwords, API keys, tokens, etc.)
        for pattern in self.config.regex_patterns or []:
            sanitized_text = re.sub(pattern, replacement_text, sanitized_text, flags=re.IGNORECASE)

        return sanitized_text

    def _sanitize_object(self, obj: dict) -> dict:
        """Sanitize a single object."""
        if not isinstance(obj, dict):
            return obj

        cleaned_obj = self._sanitize_string_values(obj)

        # Create a copy to avoid modifying the original
        obj = cleaned_obj.copy()

        # Handle specific Kubernetes resource types
        if "kind" in obj:
            if obj["kind"] == SECRET_KIND_NAME or obj["kind"] == SECRET_LIST_KIND_NAME:
                return self._sanitize_secret(obj)
            elif obj["kind"] in (self.config.resources_to_sanitize or []):
                if "items" in obj:
                    obj["items"] = [self._sanitize_workload(item) for item in obj["items"]]
                    return obj
                else:
                    return self._sanitize_workload(obj)

        # Recursively sanitize all dictionary fields
        return self._sanitize_dict(obj)

    def _sanitize_secret(self, obj: dict) -> dict:
        """Sanitize a secret object."""
        obj = obj.copy()
        if "items" in obj:  # SecretList
            obj["items"] = [self._sanitize_secret(item) for item in obj["items"]]
        else:  # Secret
            obj = self._remove_last_applied_configuration(obj)
            obj = self._remove_managed_fields_in_metadata(obj)
            if "data" in obj:
                obj["data"] = {}
            if "stringData" in obj:
                obj["stringData"] = {}
        return obj

    def _sanitize_workload(self, obj: dict) -> dict:
        """Sanitize containers in Pods and nested workload templates, including CronJobs."""
        obj = self._remove_last_applied_configuration(obj)
        obj = self._remove_managed_fields_in_metadata(obj)
        self._sanitize_workload_fields(obj)
        return obj

    def _sanitize_workload_fields(self, value: Any) -> None:
        """Walk workload templates without redacting Kubernetes secret references."""
        if isinstance(value, list):
            for item in value:
                self._sanitize_workload_fields(item)
        elif isinstance(value, dict):
            for key, item in value.items():
                if key in ("containers", "initContainers", "ephemeralContainers") and isinstance(item, list):
                    for container in item:
                        if isinstance(container, dict):
                            self._sanitize_container(container)
                else:
                    self._sanitize_workload_fields(item)

    def _sanitize_container(self, container: dict) -> None:
        """Redact sensitive environment values and credential-bearing command arguments."""
        if isinstance(container.get("env"), list):
            container["env"] = self._filter_env_vars(container["env"])
        argument_fields = []
        arguments = []
        for key in ("command", "args"):
            if isinstance(container.get(key), list):
                argument_fields.append((key, len(container[key])))
                arguments.extend(container[key])
        sanitized = self._sanitize_arguments(arguments)
        offset = 0
        for key, length in argument_fields:
            container[key] = sanitized[offset : offset + length]
            offset += length

    def _sanitize_arguments(self, arguments: list) -> list:
        """Redact named credential assignments and separate flag/value arguments."""
        result = arguments.copy()
        sensitive_names = (self.config.sensitive_env_vars or []) + (self.config.sensitive_field_names or [])
        redact_next = False
        for index, argument in enumerate(arguments):
            if redact_next:
                result[index] = REDACTED_VALUE
                redact_next = False
            elif isinstance(argument, str):
                result[index] = self._sanitize_shell_arguments(argument, sensitive_names)
                name, separator, _ = argument.partition("=")
                normalized_name = name.lstrip("-").replace("-", "_").lower()
                if any(sensitive.lower() in normalized_name for sensitive in sensitive_names):
                    if separator and re.fullmatch(r"--?[\w-]+|[A-Za-z_]\w*", name):
                        result[index] = name + "=" + REDACTED_VALUE
                    elif not separator and re.fullmatch(r"--?[\w-]+", argument):
                        redact_next = True
        return result

    @staticmethod
    def _sanitize_shell_arguments(argument: str, sensitive_names: list[str]) -> str:
        """Redact credential flag values embedded in shell command strings."""
        if not sensitive_names:
            return argument
        pieces: list[str] = []
        offset = 0
        value_pattern = re.compile(r"\"[^\"]*\"|'[^']*'|[^\s;|&]+")
        for match in re.finditer(r"(?<![\w-])--?[\w-]+(?:[ \t]+|=)", argument):
            if match.start() < offset:
                continue
            name = match.group().strip().rstrip("=").lstrip("-").replace("-", "_").lower()
            if any(sensitive.lower() in name for sensitive in sensitive_names):
                value = value_pattern.match(argument, match.end())
                if value:
                    pieces.extend((argument[offset : match.end()], REDACTED_VALUE))
                    offset = value.end()
        pieces.append(argument[offset:])
        return "".join(pieces)

    def _filter_env_vars(self, env_vars: list[dict]) -> list[dict]:
        """Filter out sensitive environment variables."""
        filtered_vars = []
        for env_var in env_vars:
            # Skip if the variable name contains any sensitive keywords
            if any(
                sensitive_key.lower() in env_var.get("name", "").lower()
                for sensitive_key in self.config.sensitive_env_vars or []
            ):
                # Replace the value with a placeholder
                env_var = env_var.copy()
                if "value" in env_var:
                    env_var["value"] = REDACTED_VALUE

            filtered_vars.append(env_var)
        return filtered_vars

    def _sanitize_dict(self, data: dict) -> dict:
        """Recursively sanitize a dictionary by looking for sensitive data patterns."""
        result = data.copy()

        # First remove last-applied-configuration if exists
        result = self._remove_last_applied_configuration(result)
        # Then remove managedFields in metadata if exists
        result = self._remove_managed_fields_in_metadata(result)

        for key, value in data.items():
            # Check if the key should be excluded from sanitization
            if self.config.sensitive_field_to_exclude and key in self.config.sensitive_field_to_exclude:
                result[key] = value
            # Check if the key indicates sensitive data
            elif any(sensitive in key.lower() for sensitive in self.config.sensitive_field_names):
                result[key] = REDACTED_VALUE
            elif isinstance(value, dict):
                result[key] = self._sanitize_dict(value)
            elif isinstance(value, list):
                result[key] = self._sanitize_list(value)
            else:
                result[key] = value

        return result

    def _sanitize_list(self, values: list) -> list:
        """Sanitize dictionary fields inside arbitrarily nested lists."""
        return [
            self._sanitize_dict(value)
            if isinstance(value, dict)
            else self._sanitize_list(value)
            if isinstance(value, list)
            else value
            for value in values
        ]

    def _sanitize_string_values(self, data: dict) -> dict:
        """Recursively redact PII and configured credential patterns in string values."""
        return cast(dict, self._sanitize_strings_in_value(data))

    def _sanitize_strings_in_value(self, value: Any) -> Any:
        """Apply the same string policy to raw text and structured string leaves."""
        if isinstance(value, str):
            return self._sanitize_raw_string_data(value)
        elif isinstance(value, dict):
            return {k: self._sanitize_strings_in_value(v) for k, v in value.items()}
        elif isinstance(value, list):
            return [self._sanitize_strings_in_value(item) for item in value]
        return value

    @staticmethod
    def _remove_last_applied_configuration(data: dict) -> dict:
        """Remove kubectl.kubernetes.io/last-applied-configuration annotation if it exists."""
        if "metadata" in data and "annotations" in data["metadata"]:
            if "kubectl.kubernetes.io/last-applied-configuration" in data["metadata"]["annotations"]:
                del data["metadata"]["annotations"]["kubectl.kubernetes.io/last-applied-configuration"]
            # Remove empty annotations dict if it's the last annotation
            if not data["metadata"]["annotations"]:
                del data["metadata"]["annotations"]
        return data

    @staticmethod
    def _remove_managed_fields_in_metadata(data: dict) -> dict:
        """Remove managedFields in metadata if it exists."""
        if "metadata" in data and "managedFields" in data["metadata"]:
            del data["metadata"]["managedFields"]
        return data
