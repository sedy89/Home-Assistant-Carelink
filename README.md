# Carelink Integration - Home Assistant

Custom component for Home Assistant to interact with the [Carelink platform by Medtronic](https://carelink.minimed.eu) with integrated Nightscout uploader. The api is mostly the works of [@ondrej1024](https://github.com/ondrej1024) who made
the [Python port](https://github.com/ondrej1024/carelink-python-client) from another JAVA api.

This repository is a fork of [yo-han/Home-Assistant-Carelink](https://github.com/yo-han/Home-Assistant-Carelink). [@yo-han](https://github.com/yo-han) is the original author.

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-41BDF5.svg?style=for-the-badge)](https://github.com/hacs/integration)
[!["Buy Me A Coffee"](https://www.buymeacoffee.com/assets/img/custom_images/orange_img.png)](https://www.buymeacoffee.com/yohangithub)

![Carelink integration preview](https://github.com/yo-han/Home-Assistant-Carelink/blob/develop/carelink-integration-preview.png?raw=true)

## Supported devices

- [Medtronic Guardian Connect CGM](https://hcp.medtronic-diabetes.com.au/guardian-connect) (*to be confirmed*)
- [Medtronic MiniMed 770G pump](https://www.medtronicdiabetes.com/products/minimed-770g-insulin-pump-system) (*to be confirmed*)
- [Medtronic MiniMed 780G pump](https://www.medtronic-diabetes.co.uk/insulin-pump-therapy/minimed-780g-system)

## Installation using HACS

HACS is a community store for Home Assistant. You can install [HACS](https://github.com/custom-components/hacs) and then install `Carelink Integration` from the HACS store.

Then you can install the integration [![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=carelink)

### Manual

Copy the `custom_components/carelink` to your `custom_components` folder. Reboot Home Assistant and configure the 'Carelink' integration via the integrations page or press the blue button below.

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=carelink)

## Integration Setup

### Carelink Login Data
The needed information for the authentification process can either be provided as file (=logindata.json), or entered during the initial setup of the integration.
#### Get the data
The Home Assistant Carelink Integration needs the initial login data stored in the `logindata.json` file. This file can be created **by running the login script on a PC with a screen**.
The login script from [@ondrej1024](https://github.com/ondrej1024)'s Carelink Python API, written by @palmarci (Pal Marci), was slightly modified and can be found here ["carelink_carepartner_api_login.py"](https://github.com/yo-han/Home-Assistant-Carelink/blob/develop/utils/carelink_carepartner_api_login.py).

Simply run:
```
python carelink_carepartner_api_login.py 
```

You might need to install the following Python packages to satisfy the script's dependencies:

```
- requests (pip install requests)
- OpenSSL (pip install pyOpenSSL)
- seleniumwire (pip install selenium-wire)
- curlify (pip install curlify)
- blinker version 1.7.0 (pip install blinker==1.7.0) (Issue documented here: seleniumbase/SeleniumBase#2782)
```

For Windows environment the following packages need to be installed too:

```
setuptools (pip install setuptools)
packaging (pip install packaging)
```

The script opens a Firefox web browser (so make sure Firefox is installed on your machine) with the Carelink login page. You have to provide your Carelink patients or follower credentials (recommended) and solve the reCAPTCHA.
On successful completion of the login, the data file will be created with the following structure:

![grafik](https://github.com/sedy89/Home-Assistant-Carelink/assets/65983953/35a60542-03fc-4deb-a14c-c96b0155bdd4)

#### Provide the data
Either the content of the `logindata.json` file can be taken over into the setup of the HA Carelink integration, or the entire file can be uploaded into the custom_components/carelink folder (recommended).

![grafik](https://github.com/sedy89/Home-Assistant-Carelink/assets/65983953/0a1d8773-7905-4fec-9bff-b3a0f01817b9)

All parameters during setup are optional and a provided file will have a higher priority and overwrite the manual configuration.
If the file was copied to `custom_components/carelink` before the integration setup was started in Home Assistant, all parameters during the setup can stay empty.
With this information, the Home Assistant Carelink Integration will be able to automatically refresh the login data when it expires.
It should be able to do so within one week of the last refresh.

### Scan Interval
The scan interval of the integration can be configured during the integration setup.
Users can configure anything between 30 and 300 seconds. Default is 60 seconds.

### Phone notification fallback (optional)

When Medtronic CareLink is unavailable, or its glucose timestamp is older than a configured number of minutes, the integration can read a live MiniMed Mobile status notification from the Home Assistant Android Companion app. A single stale CareLink poll stays on CareLink; phone fallback starts after two consecutive stale polls. A CareLink fetch failure switches immediately. As soon as CareLink returns a fresh reading, the integration switches back to CareLink on the next poll.

The fallback is off until a phone notification entity is set. Config entries created before this option existed keep working with no changes.

**Live hybrid mode** (`phone_hybrid_mode`) is optional and off by default. When it is on and a phone notification entity is configured, every poll reads the phone as well as CareLink. If CareLink is still inside the stale window and the phone has a genuinely newer reading, live glucose, trend, timestamp, delta, and active insulin come from the phone immediately. Battery, reservoir, sensor duration, basal, pump status, history, and real boluses stay on CareLink. Full `phone_fallback` is still reserved for a CareLink fetch failure or a stale timeout after two consecutive stale polls, so a delayed CareLink batch does not flip the outage source every few minutes.

During setup the fallback step can be left blank. Later, open **Settings → Devices & services → Carelink → Configure** and set:

| Option | Purpose |
| --- | --- |
| Phone last notification entity | Android Companion `last_notification` sensor. Example: `sensor.phone_last_notification`. |
| Phone active notification count entity | Optional backup when another app overwrites the last notification. Example: `sensor.phone_active_notification_count`. Enable the Companion option that includes notification contents in this sensor's attributes. |
| Treat glucose as stale after (minutes) | Age after which a CareLink or phone reading is too old to use. Default `12`, allowed range `5`–`60`. |
| High glucose limit entity (mg/dL) | Optional `sensor`, `input_number`, or `number` holding the active high limit in mg/dL. A schedule template sensor is valid here. |
| Low glucose limit entity (mg/dL) | Optional `sensor`, `input_number`, or `number` holding the active low limit in mg/dL. A schedule template sensor is valid here. |
| Simulate CareLink outage entity | Optional `input_boolean`. While it is `on`, CareLink is treated as unavailable so the fallback path can be tested. |
| High alert snooze entity (minutes) | Optional `input_number`, `number`, or `sensor` with the high-alert repeat interval in minutes. A valid non-negative value overrides the numeric default. |
| Low alert snooze entity (minutes) | Optional `input_number`, `number`, or `sensor` with the low-alert repeat interval in minutes. A valid non-negative value overrides the numeric default. |
| High alert snooze (minutes) | Repeat interval for a simulated high alert. Default `40`, allowed range `0`–`240`. `0` repeats the alert on every poll. |
| Low alert snooze (minutes) | Repeat interval for a simulated low alert. Default `15`, allowed range `0`–`180`. `0` repeats the alert on every poll. |
| Live hybrid mode | Optional boolean, default off. When a phone notification entity is set, merge a genuinely newer phone glucose and IOB onto CareLink without waiting for the stale timeout. |

Only a MiniMed Mobile status notification (`com.medtronic.diabetes.minimedmobile` and a status channel, or the same status format) with a numeric glucose value is accepted. Values may be mg/dL or mmol/L. Trend arrows (`↑`, `↑↑`, `↑↑↑`, `↓`, `↓↓`, `↓↓↓`) and an active insulin amount (`U` or `IE`, with `.` or `,`) are used when they are present. Non-numeric states such as `---`, connecting, or updating are ignored. If the phone has no fresh numeric reading, CareLink's unavailable or stale result is left unchanged so existing stale-data and connection alarms still run.

If MiniMed Mobile loses the Bluetooth connection to the pump, the status notification becomes unparseable (`---`, connecting, or reconnecting). After the phone reconnects, Android can briefly re-post the cached pre-disconnect reading with a new timestamp about 10 seconds before the real updated reading arrives. Phone fallback and hybrid mode wait until that notification is at least 25 seconds old before treating it as a new reading. Continuous updates that were never disconnected are used immediately. After the settle window, a reading is accepted even when the glucose value matches the pre-disconnect value.

When CareLink reports that the pump is disconnected, or both pump battery and reservoir are `0` while pump telemetry is disconnected or missing, **Pump battery level** and **Reservoir level** keep the last valid values instead of dropping to `0%`. If no valid value has been seen yet, those sensors stay unavailable. A genuine `0%` reservoir is still shown when the pump is connected and pump battery is above `0`.

While the fallback is active, the connection sensors are reported on, because a fresh numeric phone reading shows that the phone is receiving pump and sensor data. If a high or low limit entity currently holds a number, glucose outside that limit can set **Active Notification** to a simulated high or low alert. The integration remembers the latest high and low alert times from real CareLink pump alarms and from earlier simulated alerts. A new simulated alert fires only when that direction has no recorded alert yet, the snooze interval is `0`, or the snooze interval has elapsed. After a simulated alert fires, the next poll clears **Active Notification** until the snooze interval elapses, so automations that watch a non-empty notification do not repeat during the snooze window. Glucose back inside the limits also clears the notification, while the last alert time is kept so a brief bounce across the limit does not fire again. Simulated alerts run only in `phone_fallback`. In `phone_hybrid`, CareLink is still healthy, so **Active Notification** stays on CareLink's real notification state. When Nightscout is configured, that glucose is uploaded as an SGV entry. Fallback device status includes live active insulin and, when CareLink reported them within the last 60 minutes, the last pump battery and reservoir values.

MiniMed Mobile re-posts the same glucose when only active insulin changes. If a phone notification repeats the current mg/dL within 330 seconds (5.5 minutes) of the first time that value was seen, **Last glucose update** stays on that first-seen timestamp while active insulin and trend still update. After 330 seconds with the same mg/dL, or as soon as the mg/dL changes, the glucose timestamp advances.

The sensor named **Data source** (`sensor.data_source`) reports `carelink`, `phone_hybrid`, or `phone_fallback`. The same value is the `data_source` attribute on both glucose sensors. The examples below use generic entity ids. Substitute the ids Home Assistant assigned if they differ. The glucose sensors are usually `sensor.last_glucose_level_mmol` and `sensor.last_glucose_level_mg_dl`. `sensor.phone_last_notification` is the Android Companion sensor selected as the phone last notification entity.

#### Dashboard

A conditional card stays hidden while CareLink is the source and appears only when `phone_fallback` is active:

```yaml
type: conditional
conditions:
  - condition: state
    entity: sensor.data_source
    state: phone_fallback
card:
  type: markdown
  content: >
    **Phone fallback is active.**

    Glucose: {{ states('sensor.last_glucose_level') }}

    Source: {{ state_attr('sensor.last_glucose_level', 'data_source') }}
```

#### Automation

Notify when the source switches to `phone_fallback`, and again when it recovers to `carelink`:

```yaml
alias: CareLink data source
triggers:
  - trigger: state
    entity_id: sensor.data_source
    from: carelink
    to: phone_fallback
    id: fallback
  - trigger: state
    entity_id: sensor.data_source
    from: phone_fallback
    to: carelink
    id: recovered
actions:
  - choose:
      - conditions:
          - condition: trigger
            id: fallback
        sequence:
          - action: notify.mobile_app_phone
            data:
              title: Glucose source
              message: >
                CareLink is unavailable. Phone notification fallback is active.
                Glucose is {{ states('sensor.last_glucose_level') }}.
      - conditions:
          - condition: trigger
            id: recovered
        sequence:
          - action: notify.mobile_app_phone
            data:
              title: Glucose source
              message: CareLink has recovered.
mode: single
```

While `phone_fallback` is active and the optional high and low limit entities are configured, `sensor.active_notification` updates with a simulated high or low alert when glucose is outside those limits and the snooze interval for that direction has elapsed. The sensor then clears until the next allowed repeat, and it also clears when glucose is back in range. A real pump high or low alarm recorded from CareLink counts toward the same snooze window, so a brief switch into `phone_fallback` does not duplicate an alarm that already fired. Existing alarm automations that watch `sensor.active_notification` keep working during phone fallback. Live hybrid mode leaves CareLink's real notification in place.

### Glucose history

Both glucose sensors expose a compact `glucose_history` attribute: a chronologically sorted list of `[epoch_ms, value]` pairs covering the last 6 hours. The mg/dL sensor stores integer mg/dL values. The mmol/L sensor stores mmol/L values rounded to 1 decimal. CareLink `sgs` readings are the source of truth. While `phone_hybrid` or `phone_fallback` is active, live phone readings fill the chart until CareLink returns the pump history and backfills any offline gap.

Dashboard cards such as `apexcharts-card` can read that attribute directly:

```yaml
type: custom:apexcharts-card
graph_span: 6h
series:
  - entity: sensor.last_glucose_level_mg_dl
    data_generator: |
      return entity.attributes.glucose_history || [];
```

### Nightscout
To use the Nightscout uploader, it is mandatory to provide the Nightscout URL and the Nightscout API secret.
The Nightscout uploader can upload all SG data and add Treatments with the amount of carbs and insulin. Recommended bolus-wizard meals stay `Meal` treatments. SmartGuard auto-corrections stay `Correction Bolus` treatments. Manual boluses, recommended boluses without a matching meal marker, completed square or dual boluses, unpaired carb entries, and successful calibrations are uploaded as well. Incomplete boluses and zero-unit entries are skipped. After this support is installed, those newly covered treatments are uploaded from that point forward and are not written back from the CareLink history window.

Active insulin (IOB) reported by the pump is uploaded natively in `/api/v1/devicestatus` under `pump.iob.bolusiob` (rounded to 2 decimals) with a UTC `created_at` timestamp. Nightscout's `iob` plugin displays the pump's active insulin directly. CareLink pump-local times are converted to UTC before upload.

Remaining insulin in the reservoir is uploaded in `pump.reservoir` (`reservoirRemainingUnits`). Nightscout's `pump` plugin shows the actual remaining reservoir units.

Pump battery percentage is uploaded in `pump.battery.percent` when it is an integer from 1 to 100. `pumpBatteryLevelPercent` is used first. A pump value of `0` or a missing pump value falls back to `medicalDeviceBatteryLevelPercent`. Values of `-1`, `0`, missing, or non-numeric are omitted so a follower does not show `0%` or `-1%`. `pump.battery.status` and `pump.battery.voltage` are still uploaded. Nightscout's pump plugin and xDrip+'s Nightscout Follower read `pump.battery.percent`.

Enable the Nightscout `iob` and `pump` plugins to display active insulin, reservoir units, and pump battery percentage.

#### Phone fallback and empty CareLink responses

Nightscout is updated after the integration chooses `carelink`, `phone_hybrid`, or `phone_fallback`.

When the source is `phone_hybrid`, CareLink's normal Nightscout sync still runs for real boluses, CareLink SGVs, battery, reservoir, and history. The phone's live SGV is then uploaded with the same rules as phone fallback. Hybrid device status carries CareLink battery and reservoir plus the phone's live `pump.iob.bolusiob`. Estimated `Correction Bolus` treatments are not created in hybrid mode, because CareLink is still online and delivers the real boluses. Hybrid mode does not start the 15-minute phone-fallback bolus timer.

When the source is `phone_fallback` or `phone_hybrid`, the current glucose is uploaded as an `sgv` entry (`type`, integer `sgv` in mg/dL, `date`, `dateString`, `direction`, and `device`). The same glucose timestamp is uploaded once, so the regular poll does not create a duplicate entry. A phone SGV whose timestamp is not newer than the last uploaded Nightscout point is skipped. If the phone mg/dL matches that last uploaded SGV, the value is treated as an IOB-only re-post and is not uploaded again until at least 330 seconds have passed. If the mg/dL changed, the new reading uploads immediately so a real 5-minute value is not held behind a cooldown from the previous number.

When that reading includes active insulin, including `0`, the same upload sends one `/api/v1/devicestatus` record. `pump.iob.bolusiob` is the live value from the phone notification, rounded to 2 decimals. `pump.iob.timestamp` and `created_at` are that reading's time in UTC (`YYYY-MM-DDTHH:MM:SS.000Z`), the same form used for CareLink device status. `device` is `Home Assistant Carelink`, the same name used on fallback glucose entries and treatments. If CareLink reported pump battery or reservoir within the last 60 minutes, those values are included so Nightscout does not flash `0%` or an empty reservoir. Older or missing CareLink levels are omitted; the upload never invents a `0`. Nightscout's IOB display reads `pump.iob.bolusiob` from this record, including while insulin is steady or falling. A phone reading with no active insulin does not upload device status.

If active insulin is at least 0.05 U higher than the last known value, a `Correction Bolus` treatment is uploaded for that difference (`insulin` is the difference, `enteredBy` is `Home Assistant Carelink`) only after phone fallback has been active for 15 minutes. Shorter CareLink delays do not create an estimated bolus, so a later CareLink backfill is not double-counted. Live `pump.iob.bolusiob` still uploads during those short fallbacks. The treatment has no carbohydrate amount and no carb ratio. A decrease, an unchanged value, or a change below 0.05 U does not create a bolus. The first reading after a restart, when no previous active insulin is known, does not create one either. CareLink updates and phone readings both refresh the remembered active insulin, including when it falls, so the next outage compares against the latest value. xDrip+ still computes IOB from treatments, so the estimated bolus remains part of the upload.

A CareLink response of `null` or `{}` uploads nothing: no device status and no entries. A Nightscout error is logged and Home Assistant sensor updates continue. When CareLink returns a non-empty payload and stays the selected source, the existing device status, glucose, and treatment upload is unchanged.

#### Uploaded data
- DeviceStatus
- Glucose entries
- Basal
- Bolus
- AutoBolus
- Manual bolus
- Carb entries
- Calibration BG checks
- Alarms
- Alerts
- Messages

#### Alarm names
`sensor.last_alarm` and `sensor.active_notification` store a `messageId`. The Nightscout note for that alarm is the same id with the `BC_SID_` or `BC_MESSAGE_` prefix removed.

Known numeric `faultId` values keep their existing names. Added names use that same style. They are community labels taken from public CareLink follower tables. String handling for ids such as `alert.sg.threshold.low` is ported from [@yo-han](https://github.com/yo-han)'s [Home-Assistant-Carelink#134](https://github.com/yo-han/Home-Assistant-Carelink/pull/134).

An unmapped numeric code is `UNKNOWN_<faultId>` in Home Assistant and in Nightscout, for example `UNKNOWN_900`. A non-numeric id is shown as CareLink sent it. A missing id is `UNKNOWN`. To ask for a new code, open an issue with the `faultId`, the alert type (alarm, alert, or message), and the text shown on the pump. Leave out account names, serial numbers, and glucose values.

## Enable debug logging

The [logger](https://www.home-assistant.io/integrations/logger/) integration lets you define the level of logging activities in Home Assistant. Turning on debug mode will show more information about unsupported devices in your logbook.

```yaml
logger:
  default: critical
  logs:
    custom_components.carelink: debug
```

## Limitations

- CareLink MFA is not supported
- Notification messages are in English

## Requirements

- CareLink follower account (with MFA NOT ENABLED)
- Guardian Connect CGM outside US: patient or care partner account
- Guardian Connect CGM inside US: **not tested yet!** (possibly a care partner account)
- 7xxG pump outside US: care partner account (same as for Medtronic CareLink Connect app)
- 7xxG pump inside US: care partner account (same as for Medtronic CareLink Connect app)
