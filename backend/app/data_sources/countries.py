"""
Country reference data: ISO 3166-1 alpha-2 → English name and primary IANA time zone.

Names are what B2B data providers expect in location filters. The time zone is a default
used for quiet hours when the provider does not return one; multi-zone countries use their
most populous business zone and should be refined from the contact's city when known.
"""

from __future__ import annotations

COUNTRIES: dict[str, tuple[str, str]] = {
    # Gulf & Middle East
    "SA": ("Saudi Arabia", "Asia/Riyadh"),
    "AE": ("United Arab Emirates", "Asia/Dubai"),
    "KW": ("Kuwait", "Asia/Kuwait"),
    "QA": ("Qatar", "Asia/Qatar"),
    "BH": ("Bahrain", "Asia/Bahrain"),
    "OM": ("Oman", "Asia/Muscat"),
    "JO": ("Jordan", "Asia/Amman"),
    "LB": ("Lebanon", "Asia/Beirut"),
    "IQ": ("Iraq", "Asia/Baghdad"),
    "TR": ("Turkey", "Europe/Istanbul"),
    "IL": ("Israel", "Asia/Jerusalem"),
    # North Africa
    "EG": ("Egypt", "Africa/Cairo"),
    "MA": ("Morocco", "Africa/Casablanca"),
    "DZ": ("Algeria", "Africa/Algiers"),
    "TN": ("Tunisia", "Africa/Tunis"),
    "LY": ("Libya", "Africa/Tripoli"),
    # Europe
    "GB": ("United Kingdom", "Europe/London"),
    "IE": ("Ireland", "Europe/Dublin"),
    "DE": ("Germany", "Europe/Berlin"),
    "AT": ("Austria", "Europe/Vienna"),
    "CH": ("Switzerland", "Europe/Zurich"),
    "FR": ("France", "Europe/Paris"),
    "BE": ("Belgium", "Europe/Brussels"),
    "NL": ("Netherlands", "Europe/Amsterdam"),
    "LU": ("Luxembourg", "Europe/Luxembourg"),
    "ES": ("Spain", "Europe/Madrid"),
    "PT": ("Portugal", "Europe/Lisbon"),
    "IT": ("Italy", "Europe/Rome"),
    "PL": ("Poland", "Europe/Warsaw"),
    "SE": ("Sweden", "Europe/Stockholm"),
    "NO": ("Norway", "Europe/Oslo"),
    "DK": ("Denmark", "Europe/Copenhagen"),
    "FI": ("Finland", "Europe/Helsinki"),
    "GR": ("Greece", "Europe/Athens"),
    "RO": ("Romania", "Europe/Bucharest"),
    "CZ": ("Czech Republic", "Europe/Prague"),
    # Americas
    "US": ("United States", "America/New_York"),
    "CA": ("Canada", "America/Toronto"),
    "MX": ("Mexico", "America/Mexico_City"),
    "BR": ("Brazil", "America/Sao_Paulo"),
    "AR": ("Argentina", "America/Argentina/Buenos_Aires"),
    "CL": ("Chile", "America/Santiago"),
    "CO": ("Colombia", "America/Bogota"),
    # Asia-Pacific
    "IN": ("India", "Asia/Kolkata"),
    "PK": ("Pakistan", "Asia/Karachi"),
    "SG": ("Singapore", "Asia/Singapore"),
    "MY": ("Malaysia", "Asia/Kuala_Lumpur"),
    "ID": ("Indonesia", "Asia/Jakarta"),
    "PH": ("Philippines", "Asia/Manila"),
    "TH": ("Thailand", "Asia/Bangkok"),
    "VN": ("Vietnam", "Asia/Ho_Chi_Minh"),
    "JP": ("Japan", "Asia/Tokyo"),
    "KR": ("South Korea", "Asia/Seoul"),
    "CN": ("China", "Asia/Shanghai"),
    "HK": ("Hong Kong", "Asia/Hong_Kong"),
    "AU": ("Australia", "Australia/Sydney"),
    "NZ": ("New Zealand", "Pacific/Auckland"),
    # Sub-Saharan Africa
    "ZA": ("South Africa", "Africa/Johannesburg"),
    "NG": ("Nigeria", "Africa/Lagos"),
    "KE": ("Kenya", "Africa/Nairobi"),
}

_BY_NAME = {name.lower(): code for code, (name, _) in COUNTRIES.items()}


class UnsupportedCountryError(ValueError):
    pass


def country_name(code: str) -> str:
    try:
        return COUNTRIES[code.upper()][0]
    except KeyError as exc:
        raise UnsupportedCountryError(f"country code '{code}' is not supported yet") from exc


def default_timezone(code: str) -> str:
    try:
        return COUNTRIES[code.upper()][1]
    except KeyError as exc:
        raise UnsupportedCountryError(f"country code '{code}' is not supported yet") from exc


def code_for_name(name: str | None) -> str | None:
    if not name:
        return None
    return _BY_NAME.get(name.strip().lower())
