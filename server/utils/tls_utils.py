"""Certificate verification for connections to ORBIT's internal services."""

import logging
import ssl
from typing import Any

logger = logging.getLogger(__name__)

# OpenSSL X509_V_ERR_* codes
_EXPIRED = 10
_UNTRUSTED = (18, 19, 20, 21)
_WRONG_HOST = (62, 64)  # hostname, IP address


class CertificateConfigurationError(Exception):
    """A server's certificate failed verification, or the configured CA file can't be used."""


def resolve_tls_verification(section: dict[str, Any], setting: str) -> tuple[bool, str | None]:
    """Return (verify, ca_certs) for a service's config section, e.g. internal_services.redis.

    Only a real False turns verification off: config loading has already
    turned recognized values into booleans and rejected the others.

    Raises:
        CertificateConfigurationError: If the CA file can't be used.
    """
    if section.get('verify_certs') is False:
        logger.warning(
            "Certificate verification is off (%s.verify_certs: false). "
            "Anyone able to intercept this connection can read it, including the password.", setting
        )
        return False, None

    ca_certs = section.get('ca_certs')
    if ca_certs is None or ca_certs == '':
        return True, None
    _check_ca_file(ca_certs, f"{setting}.ca_certs")
    return True, ca_certs


def elasticsearch_tls_options(es_config: dict[str, Any]) -> dict[str, Any]:
    """Build the client's TLS arguments. Empty for http nodes, where the client rejects ca_certs."""
    if not str(es_config.get('node', '')).lower().startswith('https'):
        return {}
    verify, ca_certs = resolve_tls_verification(es_config, 'internal_services.elasticsearch')
    if not verify:
        return {'verify_certs': False, 'ssl_show_warn': False}
    return {'verify_certs': True, **({'ca_certs': ca_certs} if ca_certs else {})}


def _check_ca_file(path: Any, setting: str) -> None:
    if not isinstance(path, str):
        raise CertificateConfigurationError(f"{setting}: must be the path of one CA file, not {path!r}")
    try:
        ssl.create_default_context(cafile=path)
    except FileNotFoundError as e:
        raise CertificateConfigurationError(f"{setting}: CA file not found: {path}") from e
    except ssl.SSLError as e:  # a subclass of OSError, so it goes first
        raise CertificateConfigurationError(
            f"{setting}: {path} is not a valid CA file. It must contain PEM certificates. ({e})"
        ) from e
    except OSError as e:
        raise CertificateConfigurationError(
            f"{setting}: can't read CA file {path}: {e.strerror}. Check its permissions and that it is a file."
        ) from e
    except ValueError as e:  # e.g. a null byte
        raise CertificateConfigurationError(f"{setting}: invalid path {path!r}: {e}") from e


def certificate_error(error: BaseException, setting: str, address_key: str) -> CertificateConfigurationError | None:
    """Describe a failed certificate verification, or return None if that isn't what went wrong.

    Args:
        error: The exception raised by the client library.
        setting: The service's config section, e.g. internal_services.redis.
        address_key: The key in that section holding the server's address.
    """
    cause = _find_verification_error(error)
    if cause is None:
        return None

    code = cause.verify_code
    if code in _UNTRUSTED:
        detail = (
            f"its certificate isn't signed by a trusted CA. For a private or self-signed certificate, "
            f"set {setting}.ca_certs to the CA file, or set {setting}.verify_certs to false to accept "
            f"any certificate (insecure)."
        )
    elif code == _EXPIRED:
        detail = "a certificate has expired. Renew the server's certificate, and check the CA file if one is set."
    elif code in _WRONG_HOST:
        detail = f"its certificate is for a different host. Set {setting}.{address_key} to a name in the certificate."
    else:
        detail = "its certificate failed verification."
    return CertificateConfigurationError(f"{setting}: can't trust the server: {detail} ({cause.verify_message})")


def _find_verification_error(error: BaseException) -> ssl.SSLCertVerificationError | None:
    """Find the original SSL error inside a client library's exception.

    redis-py chains it as the cause. elastic-transport lists it in `errors`,
    wrapped in an aiohttp error that is also an SSLCertVerificationError but has
    no verify_code.
    """
    pending: list[Any] = [error]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if not isinstance(current, BaseException) or id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, ssl.SSLCertVerificationError) and hasattr(current, 'verify_code'):
            return current
        pending += [current.__cause__, getattr(current, 'certificate_error', None)]
        errors = getattr(current, 'errors', None)
        if isinstance(errors, (list, tuple)):
            pending += errors
    return None
