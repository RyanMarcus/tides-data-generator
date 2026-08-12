from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from faker import Faker

FAKER_LOCALE = "en_US"
STREET_NAMES = [
    "Maple",
    "Oak",
    "Cedar",
    "Elm",
    "River",
    "Harbor",
    "Broad",
    "Washington",
    "School",
    "Pine",
    "Hope",
    "Atwood",
    "Narragansett",
    "Park",
    "Smith",
    "Westminster",
    "Valley",
    "Reservoir",
    "Main",
    "High",
]

RI_CITIES = [
    "Providence",
    "Pawtucket",
    "Warwick",
    "Cranston",
    "Woonsocket",
    "Newport",
    "Central Falls",
    "East Providence",
    "North Providence",
    "West Warwick",
    "Johnston",
    "Coventry",
    "Middletown",
    "South Kingstown",
    "Lincoln",
]

RACE_ETHNICITY_VALUES = [
    "Hispanic or Latino",
    "Black or African American",
    "White",
    "Asian",
    "American Indian or Alaska Native",
    "Native Hawaiian or Other Pacific Islander",
    "Middle Eastern or North African",
    "Multiracial",
]

EMPLOYMENT_STATUS_VALUES = [
    "unemployed",
    "part-time employed",
    "full-time employed",
    "self-employed",
    "student",
    "seasonal employed",
    "temporary disability leave",
    "unable to work",
]

STATUS_VALUES = ["active", "inactive", "pending", "closed", "completed", "exited", "waitlisted"]


PERSON_SEMANTIC_MAP = {
    "Social security number": "ssn",
    "social_security_number": "ssn",
    "Date of birth": "date_of_birth",
    "date_of_birth": "date_of_birth",
    "First name": "first_name",
    "Last name": "last_name",
    "Full legal name": "full_name",
    "Full name": "full_name",
    "full_legal_name": "full_name",
    "Residential address": "address",
    "Street address": "address",
    "address": "address",
    "ZIP code": "zip_code",
    "Postal code": "zip_code",
    "City": "city",
    "State": "state",
    "Gender": "gender",
    "Sex": "gender",
    "Sex at birth": "gender",
    "Gender identity": "gender",
    "gender": "gender",
    "Race and ethnicity": "race_ethnicity",
    "Guardian full name": "guardian_name",
}


class IsoDateString(str):
    @property
    def year(self) -> int:
        return int(self[:4])


class IsoDateTimeString(str):
    @property
    def year(self) -> int:
        return int(self[:4])


def daterange_iso(start: date, end: date, rng: random.Random) -> str:
    span = max(0, (end - start).days)
    return (start + timedelta(days=rng.randint(0, span))).isoformat()


def datetime_iso(start: datetime, end: datetime, rng: random.Random) -> str:
    span = max(0, int((end - start).total_seconds()))
    return (start + timedelta(seconds=rng.randint(0, span))).isoformat(sep=" ")


def make_faker(rng: random.Random) -> Faker:
    fake = Faker(FAKER_LOCALE)
    fake.seed_instance(rng.randint(0, 2**31 - 1))
    return fake


def fake_person_name(rng: random.Random, *, fake: Faker | None = None) -> tuple[str, str, str]:
    fake = fake or make_faker(rng)
    first_name = fake.first_name()
    last_name = fake.last_name()
    return first_name, last_name, f"{first_name} {last_name}"


def fake_guardian_name(rng: random.Random, *, fake: Faker | None = None) -> str:
    fake = fake or make_faker(rng)
    return f"{fake.first_name()} {fake.last_name()}"


def fake_street_address(rng: random.Random, *, fake: Faker | None = None) -> str:
    fake = fake or make_faker(rng)
    street_number = fake.building_number()
    street_name = rng.choice(STREET_NAMES)
    street_suffix = rng.choice(["St", "Ave", "Rd", "Dr", "Ln", "Blvd", "Ct", "Pl"])
    return f"{street_number} {street_name} {street_suffix}"


def fake_ri_city(rng: random.Random) -> str:
    return rng.choice(RI_CITIES)


def fake_zip_code(rng: random.Random, *, fake: Faker | None = None) -> str:
    fake = fake or make_faker(rng)
    return fake.postcode_in_state("RI")


def fake_residential_address(rng: random.Random, *, fake: Faker | None = None) -> str:
    fake = fake or make_faker(rng)
    return f"{fake_street_address(rng, fake=fake)}, {fake_ri_city(rng)}, RI {fake_zip_code(rng, fake=fake)}"


def fake_school_identifier(rng: random.Random) -> str:
    return f"SCH-{rng.randint(100, 999)}"


def fake_generic_identifier(rng: random.Random, prefix: str = "ID") -> str:
    return f"{prefix}-{rng.randint(100000, 999999)}"


def make_person_pool(rng: random.Random, count: int) -> list[dict[str, Any]]:
    people: list[dict[str, Any]] = []
    for index in range(count):
        fake = make_faker(rng)
        first_name, last_name, full_name = fake_person_name(rng, fake=fake)
        city = fake_ri_city(rng)
        zip_code = fake_zip_code(rng, fake=fake)
        birth_year = rng.randint(1998, 2018)
        birth_date = daterange_iso(date(birth_year, 1, 1), date(birth_year, 12, 31), rng)
        people.append(
            {
                "person_index": index,
                "first_name": first_name,
                "last_name": last_name,
                "full_name": full_name,
                "guardian_name": fake_guardian_name(rng, fake=fake),
                "date_of_birth": birth_date,
                "ssn": fake.ssn(),
                "address": fake_residential_address(rng, fake=fake),
                "zip_code": zip_code,
                "city": city,
                "state": "RI",
                "gender": rng.choice(["Female", "Male", "Nonbinary"]),
                "race_ethnicity": rng.choice(RACE_ETHNICITY_VALUES),
            }
        )
    return people


@dataclass
class RuntimeContext:
    rng: random.Random
    organization_slug: str
    organization_name: str
    table_name: str
    row_index: int
    scale_factor: int
    person: dict[str, Any] | None = None
    current_row: dict[str, Any] = field(default_factory=dict)

    def person_value(self, semantic_type: str, default: Any = None) -> Any:
        if self.person is None:
            return default
        key = PERSON_SEMANTIC_MAP.get(semantic_type)
        if key is None:
            return default
        return self.person.get(key, default)

    def current(self, column_name: str, default: Any = None) -> Any:
        return self.current_row.get(column_name, default)

    def choice(self, options: list[Any]) -> Any:
        return self.rng.choice(options)

    def boolean(self, probability_true: float = 0.5) -> bool:
        return self.rng.random() < probability_true

    def randint(self, minimum: int, maximum: int) -> int:
        return self.rng.randint(minimum, maximum)

    def uniform(self, minimum: float, maximum: float) -> float:
        return round(self.rng.uniform(minimum, maximum), 2)

    def normal_int(self, mean: float, stddev: float, minimum: int, maximum: int) -> int:
        value = int(round(self.rng.gauss(mean, stddev)))
        return max(minimum, min(maximum, value))

    def iso_date(self, start_year: int = 2018, end_year: int = 2024) -> IsoDateString:
        start = date(start_year, 1, 1)
        end = date(end_year, 12, 31)
        span = max(0, (end - start).days)
        return IsoDateString((start + timedelta(days=self.rng.randint(0, span))).isoformat())

    def iso_datetime(self, start_year: int = 2018, end_year: int = 2024) -> IsoDateTimeString:
        start = datetime(start_year, 1, 1, 0, 0, 0)
        end = datetime(end_year, 12, 31, 23, 59, 59)
        span = max(0, int((end - start).total_seconds()))
        return IsoDateTimeString((start + timedelta(seconds=self.rng.randint(0, span))).isoformat(sep=" "))

    def fake_identifier(self, prefix: str) -> str:
        return f"{prefix}_{self.row_index + 1:06d}"


def default_value_for_semantic(
    *,
    semantic_type: str,
    physical_type: str,
    rng: random.Random,
    person: dict[str, Any] | None,
) -> Any:
    if person is not None:
        key = PERSON_SEMANTIC_MAP.get(semantic_type)
        if key and key in person:
            return person[key]
    if physical_type == "integer":
        if semantic_type.lower() == "age":
            return rng.randint(5, 24)
        if "grade" in semantic_type.lower():
            return rng.randint(1, 12)
        if semantic_type.lower() == "count":
            return rng.randint(1, 6)
        return rng.randint(0, 100)
    if physical_type == "real":
        if semantic_type.lower() == "currency_amount":
            return round(rng.uniform(500, 5000), 2)
        return round(rng.uniform(0, 100), 2)
    if physical_type == "boolean":
        return rng.random() < 0.5
    if physical_type == "date":
        return daterange_iso(date(2018, 1, 1), date(2024, 12, 31), rng)
    if physical_type == "datetime":
        return datetime_iso(
            datetime(2018, 1, 1, 0, 0, 0),
            datetime(2024, 12, 31, 23, 59, 59),
            rng,
        )
    semantic_lower = semantic_type.lower()
    if semantic_lower in {"full legal name", "full name", "full_legal_name"}:
        if person is not None:
            return person["full_name"]
        return fake_person_name(rng)[2]
    if "guardian" in semantic_lower and "name" in semantic_lower:
        if person is not None and person.get("guardian_name"):
            return person["guardian_name"]
        return fake_guardian_name(rng)
    if semantic_lower in {"social security number", "social_security_number"}:
        return make_faker(rng).ssn()
    if "student identifier" in semantic_lower:
        return f"S{rng.randint(1000000, 9999999)}"
    if "school identifier" in semantic_lower:
        return fake_school_identifier(rng)
    if "identifier" in semantic_lower:
        return fake_generic_identifier(rng)
    if semantic_lower in {"gender", "demographic_gender"} or "gender" in semantic_lower or "sex" in semantic_lower:
        return rng.choice(["Female", "Male", "Nonbinary"])
    if "race_ethnicity" in semantic_lower or "race" in semantic_lower or semantic_lower == "demographic attribute":
        if person is not None and person.get("race_ethnicity"):
            return person["race_ethnicity"]
        return rng.choice(RACE_ETHNICITY_VALUES)
    if "school year" in semantic_lower:
        start_year = rng.randint(2018, 2024)
        return f"{start_year}-{start_year + 1}"
    if "relationship" in semantic_lower:
        return rng.choice(["self", "child", "spouse", "partner", "sibling", "guardian", "other_relative"])
    if "housing_status" in semantic_lower or semantic_lower == "housing assistance enrollment status":
        return rng.choice(
            [
                "homeless",
                "emergency shelter",
                "transitional housing",
                "permanent housing",
                "precariously housed",
                "stably housed",
            ]
        )
    if "employment status" in semantic_lower:
        return rng.choice(EMPLOYMENT_STATUS_VALUES)
    if "provider type" in semantic_lower:
        return rng.choice(["clinic", "hospital", "community_program", "school_based_provider", "laboratory"])
    if "encounter type" in semantic_lower:
        return rng.choice(["behavioral_health_visit", "emergency_medical_service", "sti_screening", "substance_use_service"])
    if "clinical issue" in semantic_lower:
        return rng.choice(["behavioral_health", "substance_use", "sexual_health", "primary_care"])
    if "geographic region" in semantic_lower:
        return rng.choice(
            [
                "Providence County",
                "Kent County",
                "Newport County",
                "Washington County",
                "Bristol County",
            ]
        )
    if "laboratory test type" in semantic_lower:
        return rng.choice(["HIV antibody", "HIV viral load", "HIV antigen", "CD4 count"])
    if "laboratory test result" in semantic_lower:
        return rng.choice(["positive", "negative", "detected", "not_detected", "reactive", "nonreactive"])
    if "organization name" in semantic_lower:
        return rng.choice(["Housing Authority", "Department of Public Health", "School District"])
    if "attendance_status" in semantic_lower or semantic_lower == "attendance status":
        return rng.choice(["present", "absent", "tardy"])
    if "absence_reason" in semantic_lower or semantic_lower == "absence reason":
        return rng.choice(["illness", "excused", "unexcused", "truancy"])
    if "chronic_absenteeism" in semantic_lower or "truancy" in semantic_lower:
        return rng.random() < 0.15
    if "hiv diagnosis status" in semantic_lower or semantic_lower == "hiv_diagnosis_status":
        return rng.random() < 0.05
    if "treatment engagement" in semantic_lower:
        return rng.random() < 0.8
    if "program_outcome" in semantic_lower:
        return rng.choice(
            [
                "placed in permanent housing",
                "still enrolled",
                "exited without placement",
                "returned to homelessness",
            ]
        )
    if "program_type" in semantic_lower:
        return rng.choice(["voucher", "public housing", "emergency shelter", "outreach"])
    if semantic_lower in {"program name", "program_name"}:
        return rng.choice(["housing voucher", "case management", "school support", "health outreach"])
    if "enrollment_status" in semantic_lower or semantic_lower == "education_enrollment_status":
        return rng.choice(["active", "inactive", "withdrawn", "completed", "exited"])
    if semantic_lower == "education_program_status":
        return rng.choice(["active", "completed", "withdrawn"])
    if semantic_lower == "education_program_code":
        return rng.choice(["FRL", "ELL", "SPED", "504"])
    if semantic_lower == "health_interaction_type":
        return rng.choice(["HIV_test", "counseling", "diagnosis", "treatment"])
    if semantic_lower in {"residential address", "street address", "address"}:
        if person is not None:
            return person["address"]
        return fake_residential_address(rng)
    if "zip" in semantic_lower:
        if person is not None:
            return person["zip_code"]
        return fake_zip_code(rng)
    if "address type" in semantic_lower:
        return rng.choice(["residential", "shelter", "temporary", "mailing"])
    if semantic_lower in {"zip code", "postal code"}:
        if person is not None:
            return person["zip_code"]
        return fake_zip_code(rng)
    if "status" in semantic_lower:
        return rng.choice(STATUS_VALUES)
    if "grade" in semantic_lower:
        return str(rng.randint(1, 12))
    if "county" in semantic_lower or "city" in semantic_lower:
        return fake_ri_city(rng)
    if "program" in semantic_lower:
        return rng.choice(["voucher", "outreach", "support", "monitoring"])
    if "name" in semantic_lower:
        return fake_person_name(rng)[2]
    return rng.choice(
        [
            "recorded",
            "reported",
            "standard",
            "community-based",
            "administrative",
        ]
    )


def normalize_sql_value(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    return value
