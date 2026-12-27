import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import json
import logging
import os

import httpx

from .const import (
    carelink_message_id,
)

NS_USER_AGENT= "Home Assistant Carelink"
ESTIMATED_BOLUS_NOTE = (
    "Estimated bolus from active insulin increase (phone fallback)"
)
# Newly supported treatments are uploaded only after this cutoff so a CareLink
# history window is not written back into Nightscout on upgrade.
_FUTURE_CUTOFF_FILENAME = "carelink_ns_future_treatments_{entry_id}.json"
_COMBO_BOLUS_TYPES = {"SQUARE", "EXTENDED", "DUAL", "MULTIWAVE"}
# MiniMed status arrows use one mark per step. Nightscout direction names
# follow that same count. No arrow is a flat reading.
_FALLBACK_DIRECTIONS = {
    "NONE": "Flat",
    "UP": "SingleUp",
    "UP_DOUBLE": "DoubleUp",
    "UP_TRIPLE": "TripleUp",
    "DOWN": "SingleDown",
    "DOWN_DOUBLE": "DoubleDown",
    "DOWN_TRIPLE": "TripleDown",
}
DEBUG = False

_LOGGER = logging.getLogger(__name__)


def printdbg(msg):
    """Debug logger/print function"""
    _LOGGER.debug("Nightscout API: %s", msg)

    if DEBUG:
        print(msg)

class NightscoutUploader:
    """Nightscout Uploader library"""

    def __init__(
        self,
        nightscout_url,
        nightscout_secret,
        config_path=None,
        entry_id=None,
    ):

        # Nightscout info
        self.__nightscout_url = nightscout_url.lower().rstrip('/')
        self.__hashedSecret = hashlib.sha1(nightscout_secret.encode('utf-8')).hexdigest()
        self.__is_reachable=False
        self._future_cutoff_ms = None
        self._future_cutoff_path = None
        if config_path and entry_id:
            self._future_cutoff_path = os.path.join(
                config_path, _FUTURE_CUTOFF_FILENAME.format(entry_id=entry_id)
            )

        self._async_client = None
        self.__common_headers = {
            # Common browser headers
            'API-SECRET' : self.__hashedSecret,
            'Content-Type': "application/json",
            'User-Agent': NS_USER_AGENT,
            'Accept': 'application/json',
        }

    @property
    def async_client(self):
        """Return the httpx client."""
        if not self._async_client:
            self._async_client = httpx.AsyncClient()

        return self._async_client

    async def fetch_async(self, url, headers, params=None):
        """Perform an async get request."""
        response = await self.async_client.get(
            url,
            headers=headers,
            params=params,
            follow_redirects=True,
            timeout=30,
        )
        return response

    async def post_async(self, url, headers, data=None, params=None):
        """Perform an async post request."""
        response = await self.async_client.post(
            url,
            headers=headers,
            params=params,
            data=data,
            follow_redirects=True,
            timeout=30,
        )
        return response

    def __get_carbs(self, input_insulin, input_meal):
        result = dict()
        for marker in input_insulin:
            for entry in marker.items():
                for meal in input_meal:
                    if entry[0] in meal:
                        result[entry[0]]={"insulin" : entry[1] , "carb" : meal[entry[0]]}
        return result

    def __get_dict_values(self, input, key, value):
        result = list()
        for marker in input:
            markerDict=dict()
            if key in marker and marker["data"] and marker["data"]["dataValues"] and value in marker["data"]["dataValues"]:
                markerDict[marker[key]]=marker["data"]["dataValues"][value]
                result.append(markerDict)
        return result

    def __traverse(self, value, key=None):
        if isinstance(value, dict):
            for k, v in value.items():
                yield from self.__traverse(v, k)
        else:
            yield key, value

    def __get_treatments(self, input, key, value):
        result = list()
        for marker in input:
            markerDict=dict()
            isType=False
            for k, v in self.__traverse(marker):
                if key == k and v == value:
                    isType=True
                    break
            if isType:
                for entry in marker.items():
                    markerDict[entry[0]]=entry[1]
                result.append(markerDict)
        return result

    def __getDataStringFromIso(self, time, tz):
        dt = datetime.fromisoformat(time.replace(".000-00:00", ""))
        dt = dt.replace(tzinfo=tz)
        dt = dt.astimezone(tz)
        timestamp = dt.timestamp()
        date = int(timestamp * 1000)
        date_string = dt.isoformat()
        return date, date_string

    async def __setDeviceStatus(self, rawdata, tz):
        printdbg("__setDeviceStatus()")
        try:
            data = self.__getDeviceStatus(rawdata, tz)
        except Exception as error:
            printdbg(f"__setDeviceStatus() exeption: {error}")
            data = []
        return await self.__set_data(
            self.__nightscout_url, data, "devicestatus"
        )

    async def __setSGS(self, rawdata, tz):
        printdbg("__setSGS()")
        try:
            data = self.__getSGS(rawdata, tz)
        except Exception as error:
            printdbg(f"__setSGS() exeption: {error}")
            data = []
        return await self.__set_data(
            self.__nightscout_url, data, "entries"
        )

    async def __setBasal(self, rawdata, tz):
        printdbg("__setBasal()")
        try:
            data = self.__getBasal(rawdata, tz)
        except Exception as error:
            printdbg(f"__setBasal() exeption: {error}")
            data = []
        return await self.__set_data(
            self.__nightscout_url, data, "treatments"
        )

    async def __setBolus(self, rawdata, tz):
        printdbg("__setBolus()")
        try:
            data = self.__getBolus(rawdata, tz)
        except Exception as error:
            printdbg(f"__setBolus() exeption: {error}")
            data = []
        return await self.__set_data(
            self.__nightscout_url, data, "treatments"
        )

    async def __setAutoBolus(self, rawdata, tz):
        printdbg("__setAutoBolus()")
        try:
            data = self.__getAutoBolus(rawdata, tz)
        except Exception as error:
            printdbg(f"__setAutoBolus() exeption: {error}")
            data = []
        return await self.__set_data(
            self.__nightscout_url, data, "treatments"
        )

    async def __setAdditionalTreatments(self, rawdata, tz):
        printdbg("__setAdditionalTreatments()")
        try:
            data = [
                entry
                for entry in self.__getAdditionalTreatments(rawdata, tz)
                if self._future_treatment(entry, self._future_cutoff_ms)
            ]
        except Exception as error:
            printdbg(f"__setAdditionalTreatments() exeption: {error}")
            data = []
        return await self.__set_data(
            self.__nightscout_url, data, "treatments"
        )

    async def __setAlarms(self, rawdata, tz):
        printdbg("__setAlarms()")
        try:
            data = self.__getAlarms(rawdata, tz)
        except Exception as error:
            printdbg(f"__setAlarms() exeption: {error}")
            data = []
        return await self.__set_data(
            self.__nightscout_url, data, "treatments"
        )

    async def __setMsgs(self, rawdata, tz):
        printdbg("__setMsgs()")
        try:
            data = self.__getMsgs(rawdata, tz)
        except Exception as error:
            printdbg(f"__setMsgs() exeption: {error}")
            data = []
        return await self.__set_data(
            self.__nightscout_url, data, "treatments"
        )

    async def __setAlerts(self, rawdata, tz):
        printdbg("__setAlerts()")
        try:
            data = self.__getAlerts(rawdata, tz)
        except Exception as error:
            printdbg(f"__setAlerts() exeption: {error}")
            data = []
        return await self.__set_data(
            self.__nightscout_url, data, "treatments"
        )

    async def __set_data(self, host, data, data_type):
        printdbg("__set_data()")
        if len(data) == 0:
            return False
        success = True
        url = f"{host}/api/v1/{data_type}"
        try:
            for entry in data:
                response = await self.post_async(
                    url,
                    headers=self.__common_headers,
                    data=json.dumps(self._record_for_upload(entry)),
                )
                if not response.status_code == 200:
                    raise ValueError("__set_data() session response is not OK " + str(response.status_code))
        except Exception as error:
            printdbg(f"__set_data() failed: exception {error}")
            success = False
        return success

    def __getMsgs(self, rawdata, tz):
        msgs=self.__get_treatments(rawdata["clearedNotifications"], "type", "MESSAGE")
        return self.__getMsgEntries(msgs, tz)

    def __getAlarms(self, rawdata, tz):
        alarms=self.__get_treatments(rawdata["clearedNotifications"], "type", "ALARM")
        return self.__getMsgEntries(alarms, tz)

    def __getAlerts(self, rawdata, tz):
        alerts=self.__get_treatments(rawdata["clearedNotifications"], "type", "ALERT")
        return self.__getMsgEntries(alerts, tz)

    def __getMsgEntries(self, raw, tz):
        result = list()
        for msg in raw:
            date, date_string=self.__getDataStringFromIso(msg["dateTime"], tz)
            # Same message id as the Home Assistant alarm sensors.
            notes = self.__getNote(carelink_message_id(msg.get("faultId")))
            if "additionalInfo" in msg and "sg" in msg["additionalInfo"] and int(msg["additionalInfo"]["sg"]) < 400:
                result.append(dict(
                    timestamp=date,
                    enteredBy=NS_USER_AGENT,
                    created_at=date_string,
                    eventType="Note",
                    glucoseType="sensor",
                    glucose=float(msg["additionalInfo"]["sg"]),
                    notes=notes
                    ))
            else:
                result.append(dict(
                    timestamp=date,
                    enteredBy=NS_USER_AGENT,
                    created_at=date_string,
                    eventType="Note",
                    notes=notes
                    ))
        return result

    def __getNote(self, msg):
        return msg.replace("BC_SID_", "").replace("BC_MESSAGE_", "")

    def __getBolus(self, raw, tz):
        meal=self.__get_treatments(raw, "type", "MEAL")
        meal_carbs = self.__get_dict_values(meal, "timestamp", "amount")
        insulin=self.__get_treatments(raw, "type", "INSULIN")
        recomm=self.__get_treatments(insulin, "activationType", "RECOMMENDED")
        recomm_insulin=self.__get_dict_values(recomm, "timestamp", "deliveredFastAmount")
        bolus_carbs=self.__get_carbs(recomm_insulin, meal_carbs)
        return self.__getMealEntries(bolus_carbs, tz)

    def __getAutoBolus(self, raw, tz):
        insulin=self.__get_treatments(raw, "type", "INSULIN")
        autocorr=self.__get_treatments(insulin, "activationType", "AUTOCORRECTION")
        return self.__getAutoBolusEntries(autocorr, tz)

    def __getBasal(self, raw, tz):
        basal=self.__get_treatments(raw, "type", "AUTO_BASAL_DELIVERY")
        return self.__getBasalEntries(basal, tz)

    def __getSGS(self, raw, tz):
        sgs=self.__get_treatments(raw, "sensorState", "NO_ERROR_MESSAGE")
        return self.__getSGSEntries(sgs, tz)

    def __getBasalEntries(self, raw, tz):
        result = list()
        for basal in raw:
            _,date_string=self.__getDataStringFromIso(basal["timestamp"], tz)
            result.append(dict(
                enteredBy=NS_USER_AGENT,
                eventType="Temp Basal",
                duration=5,
                absolute=basal["data"]["dataValues"]["bolusAmount"],
                created_at=date_string,
                ))
        return result

    def __getAutoBolusEntries(self, raw, tz):
        result = list()
        for corr in raw:
            values = self._marker_values(corr)
            if not self._marker_completed(values):
                continue
            insulin = self._positive_amount(values.get("deliveredFastAmount"))
            if insulin is None:
                continue
            date, date_string=self.__getDataStringFromIso(corr["timestamp"], tz)
            result.append(dict(
                device=NS_USER_AGENT,
                timestamp=date,
                enteredBy=NS_USER_AGENT,
                created_at=date_string,
                eventType="Correction Bolus",
                insulin=values.get("deliveredFastAmount"),
                ))
        return result

    def __getMealEntries(self, meals, tz):
        result = list()
        for time, info in meals.items():
            date, date_string=self.__getDataStringFromIso(time, tz)
            result.append(dict(
                timestamp=date,
                enteredBy=NS_USER_AGENT,
                created_at=date_string,
                eventType="Meal",
                glucoseType="sensor",
                carbs=info["carb"],
                insulin=info["insulin"],
                ))
        return result

    def _marker_values(self, marker):
        """Return CareLink marker dataValues, or an empty dict."""
        if not isinstance(marker, dict):
            return {}
        data = marker.get("data")
        if not isinstance(data, dict):
            return {}
        values = data.get("dataValues")
        return values if isinstance(values, dict) else {}

    def _marker_completed(self, values):
        """False only when CareLink reports the bolus as unfinished."""
        completed = values.get("completed")
        if completed is False:
            return False
        if isinstance(completed, str) and completed.strip().lower() == "false":
            return False
        return True

    def _positive_amount(self, value):
        """Return a finite amount greater than zero, or None."""
        number = self.__numeric(value, minimum=0)
        if number is None or number <= 0:
            return None
        return number

    def _delivered_insulin(self, values):
        """Delivered fast plus extended units, or None when nothing was given."""
        fast = self.__numeric(
            values.get("deliveredFastAmount"), minimum=0
        ) or 0.0
        extended = self.__numeric(
            values.get("deliveredExtendedAmount"), minimum=0
        ) or 0.0
        total = round(fast + extended, 3)
        if total <= 0:
            return None
        return total

    def _bolus_duration_minutes(self, values):
        for key in ("effectiveDuration", "programmedDuration"):
            duration = self.__numeric(values.get(key), minimum=0)
            if duration is not None and duration > 0:
                return duration
        return None

    def _is_combo_bolus(self, values):
        bolus_type = str(values.get("bolusType") or "").strip().upper()
        if bolus_type in _COMBO_BOLUS_TYPES:
            return True
        extended = self.__numeric(
            values.get("deliveredExtendedAmount"), minimum=0
        ) or 0.0
        programmed = self.__numeric(
            values.get("programmedExtendedAmount"), minimum=0
        ) or 0.0
        return extended > 0 or programmed > 0

    def _meal_carbs_by_timestamp(self, markers):
        meals = {}
        if not isinstance(markers, list):
            return meals
        for marker in markers:
            if not isinstance(marker, dict) or marker.get("type") != "MEAL":
                continue
            timestamp = marker.get("timestamp")
            carbs = self._positive_amount(self._marker_values(marker).get("amount"))
            if timestamp and carbs is not None:
                meals[timestamp] = carbs
        return meals

    def _existing_meal_timestamps(self, markers):
        """Timestamps already uploaded by the recommended meal-bolus path."""
        claimed = set()
        meals = self._meal_carbs_by_timestamp(markers)
        if not isinstance(markers, list):
            return claimed
        for marker in markers:
            if not isinstance(marker, dict) or marker.get("type") != "INSULIN":
                continue
            values = self._marker_values(marker)
            if values.get("activationType") != "RECOMMENDED":
                continue
            timestamp = marker.get("timestamp")
            if timestamp in meals and "deliveredFastAmount" in values:
                claimed.add(timestamp)
        return claimed

    def _treatment_identifier(self, kind, timestamp, amount):
        return f"carelink:{kind}:{timestamp}:{amount}"

    def _future_treatment(self, entry, cutoff_ms):
        timestamp = entry.get("timestamp")
        if not isinstance(timestamp, (int, float)):
            return False
        if cutoff_ms is None:
            return True
        return int(timestamp) > int(cutoff_ms)

    def __getAdditionalTreatments(self, raw, tz):
        """Build Nightscout treatments that the original meal/auto paths skip.

        Recommended boluses that already match a meal stay on the existing
        Meal upload. Auto-corrections stay on the existing Correction Bolus
        upload. Everything else here is a completed treatment with a positive
        amount: manual boluses, recommended boluses without a meal, combo
        boluses, unpaired carb entries, and successful calibrations.
        """
        result = []
        if not isinstance(raw, list):
            return result

        meals = self._meal_carbs_by_timestamp(raw)
        claimed_meals = set(self._existing_meal_timestamps(raw))

        for marker in raw:
            if not isinstance(marker, dict) or marker.get("type") != "INSULIN":
                continue
            values = self._marker_values(marker)
            activation = values.get("activationType")
            if activation == "AUTOCORRECTION":
                continue
            if not self._marker_completed(values):
                continue
            insulin = self._delivered_insulin(values)
            if insulin is None:
                continue
            timestamp = marker.get("timestamp")
            if not timestamp:
                continue
            if activation == "RECOMMENDED" and timestamp in claimed_meals:
                continue

            date, date_string = self.__getDataStringFromIso(timestamp, tz)
            carbs = meals.get(timestamp)
            if carbs is not None and timestamp not in claimed_meals:
                entry = dict(
                    timestamp=date,
                    enteredBy=NS_USER_AGENT,
                    created_at=date_string,
                    eventType="Meal",
                    glucoseType="sensor",
                    carbs=carbs,
                    insulin=insulin,
                    identifier=self._treatment_identifier("meal", timestamp, insulin),
                )
                claimed_meals.add(timestamp)
            elif self._is_combo_bolus(values):
                entry = dict(
                    device=NS_USER_AGENT,
                    timestamp=date,
                    enteredBy=NS_USER_AGENT,
                    created_at=date_string,
                    eventType="Combo Bolus",
                    insulin=insulin,
                    identifier=self._treatment_identifier("combo", timestamp, insulin),
                )
                duration = self._bolus_duration_minutes(values)
                if duration is not None:
                    entry["duration"] = duration
            else:
                entry = dict(
                    device=NS_USER_AGENT,
                    timestamp=date,
                    enteredBy=NS_USER_AGENT,
                    created_at=date_string,
                    eventType="Correction Bolus",
                    insulin=insulin,
                    identifier=self._treatment_identifier("bolus", timestamp, insulin),
                )
            result.append(entry)

        for marker in raw:
            if not isinstance(marker, dict) or marker.get("type") != "MEAL":
                continue
            timestamp = marker.get("timestamp")
            carbs = meals.get(timestamp)
            if not timestamp or carbs is None or timestamp in claimed_meals:
                continue
            date, date_string = self.__getDataStringFromIso(timestamp, tz)
            result.append(dict(
                timestamp=date,
                enteredBy=NS_USER_AGENT,
                created_at=date_string,
                eventType="Carb Correction",
                carbs=carbs,
                identifier=self._treatment_identifier("carb", timestamp, carbs),
            ))
            claimed_meals.add(timestamp)

        for marker in raw:
            if not isinstance(marker, dict) or marker.get("type") != "CALIBRATION":
                continue
            values = self._marker_values(marker)
            success = values.get("calibrationSuccess", marker.get("calibrationSuccess"))
            if success is False or (
                isinstance(success, str) and success.strip().lower() == "false"
            ):
                continue
            glucose = self._positive_amount(
                values.get("value", values.get("amount", marker.get("value")))
            )
            timestamp = marker.get("timestamp") or marker.get("dateTime")
            if glucose is None or not timestamp:
                continue
            date, date_string = self.__getDataStringFromIso(timestamp, tz)
            result.append(dict(
                timestamp=date,
                enteredBy=NS_USER_AGENT,
                created_at=date_string,
                eventType="BG Check",
                glucose=glucose,
                glucoseType="Finger",
                identifier=self._treatment_identifier("bg", timestamp, glucose),
            ))
        return result

    def _load_future_cutoff(self):
        if self._future_cutoff_ms is not None or not self._future_cutoff_path:
            return
        try:
            with open(self._future_cutoff_path, encoding="utf-8") as handle:
                payload = json.loads(handle.read())
            cutoff = payload.get("cutoff_ms")
            if isinstance(cutoff, (int, float)):
                self._future_cutoff_ms = int(cutoff)
        except FileNotFoundError:
            return
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as error:
            printdbg(f"future treatment cutoff could not be read: {error}")

    def _save_future_cutoff(self):
        if not self._future_cutoff_path or self._future_cutoff_ms is None:
            return
        directory = os.path.dirname(self._future_cutoff_path)
        tmp_path = self._future_cutoff_path + ".tmp"
        try:
            if directory:
                os.makedirs(directory, exist_ok=True)
            with open(tmp_path, "w", encoding="utf-8") as handle:
                json.dump({"cutoff_ms": self._future_cutoff_ms}, handle)
            os.replace(tmp_path, self._future_cutoff_path)
        except OSError as error:
            printdbg(f"future treatment cutoff could not be saved: {error}")

    def _ensure_future_cutoff(self):
        """Remember the first upload time so older unsupported treatments stay out."""
        self._load_future_cutoff()
        if self._future_cutoff_ms is None:
            self._future_cutoff_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
            self._save_future_cutoff()
        return self._future_cutoff_ms

    def __ns_trend(self, present, past):
        # A zero SG is not a usable previous or current reading. Direction
        # stays the historical string sentinel. Delta is omitted by the caller.
        if present["sg"] == 0 or past["sg"] == 0:
            return "null", None
        delta = present["sg"] - past["sg"]
        if delta == 0:
            trend = "Flat"
        elif delta < -30:
            trend = "TripleDown"
        elif delta < -15:
            trend = "DoubleDown"
        elif delta < -5:
            trend = "SingleDown"
        elif delta < 0:
            trend = "FortyFiveDown"
        elif delta > 30:
            trend = "TripleUp"
        elif delta > 15:
            trend = "DoubleUp"
        elif delta > 5:
            trend = "SingleUp"
        elif delta > 0:
            trend = "FortyFiveUp"
        else:
            trend = "NOT COMPUTABLE"
        return trend, delta

    def __numeric(self, value, minimum=None):
        """Return a finite float, or None when the value is not usable."""
        if isinstance(value, bool) or value is None:
            return None
        if isinstance(value, str):
            value = value.strip().replace(",", ".")
            if not value:
                return None
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        if number != number or number in (float("inf"), float("-inf")):
            return None
        if minimum is not None and number < minimum:
            return None
        return number

    def __device_name(self, rawdata):
        info = rawdata.get("medicalDeviceInformation")
        if isinstance(info, dict):
            model = info.get("modelNumber")
            if isinstance(model, str) and model.strip():
                return model.strip()
        return "CareLink"

    def __active_insulin_amount(self, rawdata):
        insulin = rawdata.get("activeInsulin")
        amount = None
        if isinstance(insulin, dict):
            amount = insulin.get("amount")
        elif insulin is not None:
            amount = insulin
        if amount is None:
            amount = rawdata.get("active_insulin")
        rounded = self.__numeric(amount, minimum=0)
        if rounded is None:
            return None
        return round(rounded, 2)

    def __format_utc(self, moment):
        """Format an aware datetime as UTC with a Z suffix."""
        utc = moment.astimezone(timezone.utc).replace(microsecond=0)
        return utc.strftime("%Y-%m-%dT%H:%M:%S.000Z")

    def __as_utc_iso(self, value, local_tz=None):
        """Parse a timestamp into an ISO-8601 UTC string.

        CareLink writes pump-local times with a fake ``-00:00`` suffix.
        Those values, and naive timestamps, use ``local_tz`` before conversion
        to UTC. ``Z``, a real numeric offset, and epoch milliseconds stay UTC.
        """
        if value is None or value == "":
            return None
        zone = local_tz or timezone.utc
        if isinstance(value, datetime):
            moment = value if value.tzinfo else value.replace(tzinfo=zone)
            return self.__format_utc(moment)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            number = float(value)
            if number > 10_000_000_000:
                number = number / 1000.0
            try:
                return self.__format_utc(datetime.fromtimestamp(number, tz=timezone.utc))
            except (OverflowError, OSError, ValueError):
                return None
        if isinstance(value, str):
            text = value.strip()
            treat_as_local = False
            if text.endswith(".000-00:00"):
                text = text[: -len(".000-00:00")]
                treat_as_local = True
            elif text.endswith("-00:00"):
                text = text[: -len("-00:00")]
                treat_as_local = True
            elif text.endswith("Z"):
                text = text[:-1] + "+00:00"
            try:
                moment = datetime.fromisoformat(text)
            except ValueError:
                return None
            if treat_as_local or moment.tzinfo is None:
                moment = moment.replace(tzinfo=zone)
            return self.__format_utc(moment)
        return None

    def __device_status_created_at(self, rawdata, local_tz=None):
        candidates = []
        insulin = rawdata.get("activeInsulin")
        if isinstance(insulin, dict):
            candidates.append(insulin.get("datetime"))
        last_sg = rawdata.get("lastSG")
        if isinstance(last_sg, dict):
            candidates.append(last_sg.get("timestamp"))
        candidates.append(rawdata.get("lastMedicalDeviceDataUpdateServerTime"))
        candidates.append(rawdata.get("last_sg_timestamp"))
        attributes = rawdata.get("active_insulin_attributes")
        if isinstance(attributes, dict):
            candidates.append(attributes.get("last_update"))
        for candidate in candidates:
            created_at = self.__as_utc_iso(candidate, local_tz)
            if created_at:
                return created_at
        return self.__format_utc(datetime.now(timezone.utc))

    def __battery_percent_missing(self, rawdata, key):
        """True when a CareLink battery percent was not reported."""
        if key not in rawdata:
            return True
        value = rawdata.get(key)
        if value is None:
            return True
        if isinstance(value, str) and not value.strip():
            return True
        return False

    def __integer_percent(self, number):
        """Return an int in 1..100, or None for any other number."""
        if number is None:
            return None
        percent = round(number)
        if abs(number - percent) > 1e-9:
            return None
        percent = int(percent)
        if 1 <= percent <= 100:
            return percent
        return None

    def __battery_percent(self, rawdata):
        """Nightscout pump.battery.percent, or None when it must be omitted.

        ``pumpBatteryLevelPercent`` is preferred. A value of 0 or a missing
        pump value falls back to ``medicalDeviceBatteryLevelPercent``, the
        same choice xDrip+'s CareLink Follower makes. Only an integer from
        1 to 100 is returned. ``-1``, ``0``, missing, and non-numeric values
        are omitted so a follower does not show a bogus percentage.
        """
        if self.__battery_percent_missing(rawdata, "pumpBatteryLevelPercent"):
            chosen = rawdata.get("medicalDeviceBatteryLevelPercent")
        else:
            pump_number = self.__numeric(rawdata.get("pumpBatteryLevelPercent"))
            if pump_number == 0:
                chosen = rawdata.get("medicalDeviceBatteryLevelPercent")
            elif pump_number is None:
                return None
            else:
                chosen = rawdata.get("pumpBatteryLevelPercent")
        return self.__integer_percent(self.__numeric(chosen))

    def __getDeviceStatus(self, rawdata, local_tz=None):
        """Build a Nightscout devicestatus record.

        Active insulin is sent as pump.iob. Reservoir is the remaining
        insulin units, and is omitted when CareLink did not provide it.
        Pump battery percentage is pump.battery.percent when it is an
        integer from 1 to 100, and is omitted otherwise.
        """
        if not isinstance(rawdata, dict):
            rawdata = {}

        pump = {}
        amount = self.__active_insulin_amount(rawdata)
        if amount is not None:
            pump["iob"] = {"bolusiob": amount}

        reservoir = self.__numeric(rawdata.get("reservoirRemainingUnits"))
        if reservoir is not None:
            pump["reservoir"] = reservoir

        battery = {}
        if rawdata.get("conduitBatteryStatus") is not None:
            battery["status"] = rawdata.get("conduitBatteryStatus")
        battery_level = self.__numeric(rawdata.get("conduitBatteryLevel"))
        if battery_level is not None:
            battery["voltage"] = battery_level
        percent = self.__battery_percent(rawdata)
        if percent is not None:
            battery["percent"] = percent
        if battery:
            pump["battery"] = battery

        status = {}
        if rawdata.get("systemStatusMessage") is not None:
            status["status"] = rawdata.get("systemStatusMessage")
        if "pumpSuspended" in rawdata and rawdata.get("pumpSuspended") is not None:
            status["suspended"] = rawdata.get("pumpSuspended")
        if status:
            pump["status"] = status

        record = {
            "device": self.__device_name(rawdata),
            "created_at": self.__device_status_created_at(rawdata, local_tz),
        }
        if pump:
            record["pump"] = pump
        return [record]

    def _datetime_date_fields(self, moment, tz):
        """Epoch milliseconds and a zoned ISO string, matching SG entries.

        Aware timestamps are converted into ``tz``. Naive timestamps are read
        as already being in ``tz``, the same way CareLink's fake ``-00:00``
        suffix is handled for treatment and SG uploads.
        """
        zone = tz or timezone.utc
        if moment.tzinfo is None:
            local = moment.replace(tzinfo=zone)
        else:
            local = moment.astimezone(zone)
        return int(local.timestamp() * 1000), local.isoformat()

    def _fallback_direction(self, trend):
        if not isinstance(trend, str):
            return "null"
        return _FALLBACK_DIRECTIONS.get(trend.strip().upper(), "null")

    def _sgv_delta(self, value):
        """Finite Nightscout SG delta, or None when the key must be omitted.

        xDrip+ parses ``delta`` as a double. The string ``"null"`` makes the
        whole entries download fail, so unknown values are left out of the
        payload instead of being sent as that string.
        """
        if isinstance(value, bool) or value is None:
            return None
        if isinstance(value, str):
            value = value.strip()
            if not value or value.lower() == "null":
                return None
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        if number != number or number in (float("inf"), float("-inf")):
            return None
        return number

    def _put_delta(self, entry, delta, *, as_float=False):
        """Add a numeric ``delta``, or leave the key out when it is unknown.

        CareLink subtraction results stay ints. Phone-fallback values are
        finite floats, matching the previous numeric upload.
        """
        if as_float or isinstance(delta, bool) or not isinstance(delta, (int, float)):
            number = self._sgv_delta(delta)
        elif isinstance(delta, float) and (
            delta != delta or delta in (float("inf"), float("-inf"))
        ):
            number = None
        else:
            number = delta
        if number is None:
            entry.pop("delta", None)
        else:
            entry["delta"] = number
        return entry

    def _record_for_upload(self, entry):
        """Drop a non-numeric ``delta`` before the entry is posted.

        Records without ``delta`` are returned unchanged. A record that
        includes ``delta`` is copied first, so the caller's dict stays as
        the builder made it.
        """
        if not isinstance(entry, dict) or "delta" not in entry:
            return entry
        record = dict(entry)
        return self._put_delta(record, record.get("delta"))

    def build_fallback_sgv_entry(self, mgdl, when, trend, tz, delta=None):
        """Build one Nightscout SGV entry from a phone-fallback reading."""
        date, date_string = self._datetime_date_fields(when, tz)
        entry = {
            "device": NS_USER_AGENT,
            "direction": self._fallback_direction(trend),
            "type": "sgv",
            "sgv": int(round(float(mgdl))),
            "date": date,
            "dateString": date_string,
            "noise": 1,
        }
        return self._put_delta(entry, delta, as_float=True)

    def build_fallback_bolus_entry(self, insulin, when, tz):
        """Build a Correction Bolus for an active-insulin increase.

        Carbohydrate fields are omitted. The insulin amount is the positive
        difference in active insulin, not a carb ratio.
        """
        date, date_string = self._datetime_date_fields(when, tz)
        return {
            "device": NS_USER_AGENT,
            "timestamp": date,
            "enteredBy": NS_USER_AGENT,
            "created_at": date_string,
            "eventType": "Correction Bolus",
            "insulin": round(float(insulin), 2),
            "notes": ESTIMATED_BOLUS_NOTE,
        }

    def _fallback_battery(self, battery):
        """Return a Nightscout battery object, or None when nothing is usable.

        Percent is kept only as an integer from 1 to 100. Status and voltage
        are copied when CareLink reported them. A missing or zero percent is
        omitted so Nightscout does not flash ``0%``.
        """
        if not isinstance(battery, dict) or not battery:
            return None
        cleaned = {}
        status = battery.get("status")
        if status is not None and not (isinstance(status, str) and not status.strip()):
            cleaned["status"] = status
        voltage = self.__numeric(battery.get("voltage"))
        if voltage is not None:
            cleaned["voltage"] = voltage
        percent = self.__integer_percent(self.__numeric(battery.get("percent")))
        if percent is not None:
            cleaned["percent"] = percent
        return cleaned or None

    def build_fallback_device_status(
        self, active_insulin, when, tz, battery=None, reservoir=None
    ):
        """Build a Nightscout devicestatus record for phone-fallback IOB.

        ``pump.iob.bolusiob`` is the live active insulin, including ``0``.
        ``pump.iob.timestamp`` and ``created_at`` are that reading's time in
        the same UTC form ``__getDeviceStatus()`` writes. Optional ``battery``
        and ``reservoir`` are included only when the caller passes last known
        CareLink values. Missing values are omitted; they are never replaced
        with ``0``. Returns None when active insulin is missing or not a
        finite number greater than or equal to zero, so the caller does not
        post an empty device status.
        """
        amount = self.__numeric(active_insulin, minimum=0)
        if amount is None:
            return None
        created_at = self.__as_utc_iso(when, tz)
        if not created_at:
            return None
        pump = {
            "iob": {
                "bolusiob": round(amount, 2),
                "timestamp": created_at,
            }
        }
        cleaned_battery = self._fallback_battery(battery)
        if cleaned_battery:
            pump["battery"] = cleaned_battery
        reservoir_value = self.__numeric(reservoir, minimum=0)
        if reservoir_value is not None:
            pump["reservoir"] = reservoir_value
        return {
            "device": NS_USER_AGENT,
            "created_at": created_at,
            "pump": pump,
        }

    def _fallback_device_status_for_upload(self, device_status):
        """Return the fallback devicestatus to post.

        ``None`` means the caller asked not to send one. A dict keeps live
        IOB and any valid carried-forward battery or reservoir. Other pump
        fields are left out. An unusable dict returns ``False`` so the upload
        is retried instead of posting an empty device status.
        """
        if device_status is None:
            return None
        if not isinstance(device_status, dict):
            return False
        pump = device_status.get("pump")
        iob = pump.get("iob") if isinstance(pump, dict) else None
        amount = None
        if isinstance(iob, dict):
            amount = self.__numeric(iob.get("bolusiob"), minimum=0)
        created_at = device_status.get("created_at")
        if amount is None or not isinstance(created_at, str) or not created_at.strip():
            return False
        timestamp = iob.get("timestamp") if isinstance(iob, dict) else None
        if not isinstance(timestamp, str) or not timestamp.strip():
            timestamp = created_at
        device = device_status.get("device")
        if not isinstance(device, str) or not device.strip():
            device = NS_USER_AGENT
        cleaned_pump = {
            "iob": {
                "bolusiob": round(amount, 2),
                "timestamp": timestamp,
            }
        }
        if isinstance(pump, dict):
            cleaned_battery = self._fallback_battery(pump.get("battery"))
            if cleaned_battery:
                cleaned_pump["battery"] = cleaned_battery
            reservoir_value = self.__numeric(pump.get("reservoir"), minimum=0)
            if reservoir_value is not None:
                cleaned_pump["reservoir"] = reservoir_value
        return {
            "device": device.strip(),
            "created_at": created_at,
            "pump": cleaned_pump,
        }

    async def send_fallback_reading(self, sgv_entry, treatment=None, device_status=None):
        """Upload a phone-fallback SGV, optional live IOB, and an optional bolus.

        Device status is posted only when ``device_status`` is a record.
        ``None`` uploads no device status. ``sgv_entry=None`` skips the SGV
        entry so live IOB and an estimated bolus can still upload during the
        fallback SGV cooldown. Returns ``(sgv_ok, treatment_ok)``.
        ``sgv_ok`` is True when the SGV was skipped on purpose.
        ``treatment_ok`` is True when there was nothing further to send.
        A failed or empty device-status upload is reported as not ok so the
        coordinator retries this reading instead of marking it sent.
        """
        printdbg("send_fallback_reading()")
        if sgv_entry is None:
            sgv_ok = True
        elif not isinstance(sgv_entry, dict) or not sgv_entry:
            return False, False
        else:
            sgv_ok = await self.__set_data(
                self.__nightscout_url, [sgv_entry], "entries"
            )
            if not sgv_ok:
                return False, False
        record = self._fallback_device_status_for_upload(device_status)
        if record is False:
            return False, False
        if record is not None:
            status_ok = await self.__set_data(
                self.__nightscout_url, [record], "devicestatus"
            )
            if not status_ok:
                return False, False
        if not treatment:
            return True, True
        treatment_ok = await self.__set_data(
            self.__nightscout_url, [treatment], "treatments"
        )
        return True, treatment_ok

    def __getSGSEntries(self, sgs, tz):
        result = list()
        trend = "null"
        for count, sg in enumerate(sgs):
            # Reset each reading. A failed calculation must not reuse the
            # previous delta, and it must not fall back to the string "null".
            delta = None
            try:
                trend, delta = self.__ns_trend(sgs[count], sgs[count-1])
            except Exception:
                pass
            date, date_string=self.__getDataStringFromIso(sg["timestamp"], tz)
            entry = dict(
                device=NS_USER_AGENT,
                direction=trend,
                type='sgv',
                sgv=float(sg["sg"]),
                date=date,
                dateString=date_string,
                noise=1,
            )
            self._put_delta(entry, delta)
            result.append(entry)
        return result

    async def __slice_recent_data_for_transmission(self, recent_data, tz):
        if not isinstance(recent_data, dict):
            recent_data = {}
        # Sending device status
        response = await self.__setDeviceStatus(recent_data, tz)
        if response:
            printdbg("sending device status was ok")
        # Sending all SGS
        if "sgs" in recent_data:
            response = await self.__setSGS(recent_data["sgs"], tz)
            if response:
                printdbg("sending SGS entries was ok")
        else:
            printdbg("No SGS data found")
        # Sending Basal
        if "markers" in recent_data:
            response = await self.__setBasal(recent_data["markers"], tz)
            if response:
                printdbg("sending basal was ok")
            # Sending all Bolus
            response = await self.__setBolus(recent_data["markers"], tz)
            if response:
                printdbg("sending meal bolus was ok")
            # Sending all auto Bolus
            response = await self.__setAutoBolus(recent_data["markers"], tz)
            if response:
                printdbg("sending auto bolus was ok")
            # Manual boluses and other treatments the meal/auto paths skip
            response = await self.__setAdditionalTreatments(recent_data["markers"], tz)
            if response:
                printdbg("sending additional treatments was ok")
        else:
            printdbg("No markers data found")
        notification_history = recent_data.get("notificationHistory") if isinstance(recent_data, dict) else None
        if notification_history:
            # Sending alarms
            response = await self.__setAlarms(notification_history, tz)
            if response:
                printdbg("sending alarm notifications was ok")
            # Sending messages
            response = await self.__setMsgs(notification_history, tz)
            if response:
                printdbg("sending message notifications was ok")
            # Sending alerts
            response = await self.__setAlerts(notification_history, tz)
            if response:
                printdbg("sending alert notifications was ok")
        else:
            printdbg("No notification history data found")

    # Periodic upload to Nightscout
    async def send_recent_data(
        self, recent_data, timezone
    ):
        printdbg("__send_recent_data()")
        # An empty CareLink body still becomes a devicestatus record with no
        # pump fields. Followers that read the latest status, including
        # xDrip+, would then lose the last real battery and reservoir values.
        if not isinstance(recent_data, dict) or len(recent_data) == 0:
            printdbg("skipping empty CareLink payload")
            return
        self._ensure_future_cutoff()
        await self.__slice_recent_data_for_transmission(recent_data, timezone)

    async def __test_server_connection(self):
        url = f"{self.__nightscout_url}/api/v1/devicestatus.json"
        response = await self.fetch_async(
                        url, headers=self.__common_headers, params={}
                    )
        if response.status_code == 200:
            self.__is_reachable = True

    # verify connection
    async def reachServer(self):
        """perform reach server check"""
        if not self.__is_reachable:
            await self.__test_server_connection()
        return self.__is_reachable

    def run_in_console(self, data):
        """If running this module directly"""
        print("Sending...")
        asyncio.run(self.reachServer())
        if self.__is_reachable:
            asyncio.run(self.send_recent_data(data))

if __name__ == "__main__":
    test_data={
                #fill me
            }
    parser = argparse.ArgumentParser(
        description="Simulate upload process to Nightscout with testdata"
    )
    parser.add_argument("-u", "--url", dest="url", help="Nightscout URL")
    parser.add_argument("-s", "--secret", dest="secret", help="Nightscout API Secret"
    )

    args = parser.parse_args()

    if args.url is None:
        raise ValueError("URL is required")

    if args.secret is None:
        raise ValueError("Secret is required")

    TESTAPI = NightscoutUploader(
        nightscout_url=args.url,
        nightscout_secret=args.secret
    )

    TESTAPI.run_in_console(test_data)