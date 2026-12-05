import logging
import upstox_client
from upstox_client.rest import ApiException
from datetime import date, datetime
import requests,json

from core.token_service import fetch_access_token

from core.token_service import fetch_access_token




# ---------------------------------------------------------------------------
# Expiries
# ---------------------------------------------------------------------------
def get_expiries(instrument_key: str, access_token: str):
    """
    Fetch all option expiries for an underlying instrument.

    Returns a sorted list of upcoming expiry dates (as datetime.date),
    or an empty list on failure / no data.
    """
    url = "https://api.upstox.com/v2/option/contract"

    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {access_token}",
    }

    params = {"instrument_key": instrument_key}

    try:
        response = requests.get(url, headers=headers, params=params, timeout=30)
        response.raise_for_status()
        payload = response.json()

        if payload.get("status") != "success":
            return []

        contracts = payload.get("data", [])
        if not contracts:
            return []

        expiry_dates = {
            str(contract.get("expiry", "")).strip()[:10]
            for contract in contracts
            if contract.get("expiry")
        }

        parsed_expiries = []
        for expiry in expiry_dates:
            try:
                parsed_expiries.append(datetime.strptime(expiry, "%Y-%m-%d").date())
            except ValueError:
                continue

        if not parsed_expiries:
            return []

        parsed_expiries.sort()

        today = date.today()
        upcoming_expiries = [e for e in parsed_expiries if e >= today]

        return upcoming_expiries if upcoming_expiries else parsed_expiries

    except requests.exceptions.HTTPError as exc:
        print(f"Upstox HTTP Error: {exc}")
        return []
    except requests.exceptions.RequestException as exc:
        print(f"Request Error: {exc}")
        return []
    except Exception as exc:
        print(f"Unexpected Error: {exc}")
        return []


# ---------------------------------------------------------------------------
# Last price
# ---------------------------------------------------------------------------
def get_last_price(instrument_key: str, access_token: str):
    """Fetch last traded price for the given instrument."""
    configuration = upstox_client.Configuration()
    configuration.access_token = access_token
    api_instance = upstox_client.MarketQuoteV3Api(upstox_client.ApiClient(configuration))

    try:
        response = api_instance.get_ltp(instrument_key=instrument_key)
        payload = response.to_dict() if hasattr(response, "to_dict") else response
        return payload["data"][instrument_key.replace("|", ":")]["last_price"]
    except ApiException as e:
        print(f"Exception when calling MarketQuoteV3Api->get_ltp: {e}")
        return None
    except Exception as e:
        print(f"Unexpected error fetching LTP: {e}")
        return None


# ---------------------------------------------------------------------------
# Option chain (returns filtered strikes)
# ---------------------------------------------------------------------------
def get_option_chain(
    instrument_key: str,
    expiry: str,
    spot_price: float,
    access_token: str,
    strike_range: int = 1000,
    access_token: str | None = None,
):
    """
    Fetch the option chain for a given instrument + expiry and return
    strikes within `spot_price ± strike_range`, sorted by strike ascending.

    Parameters
    ----------
    instrument_key : str
        e.g. "NSE_INDEX|Nifty 50"
    expiry : str
        Expiry date string in "YYYY-MM-DD" format.
    spot_price : float
        Underlying last traded / spot price.
    access_token : str
        Upstox access token.
    strike_range : int
        Points around spot price to keep. Default 1000.

    Returns
    -------
    list[dict]
        Filtered option chain records (same shape as API response),
        sorted by strike_price ascending. Empty list on failure.
    """
    configuration = upstox_client.Configuration()
    configuration.access_token = access_token
    api_instance = upstox_client.OptionsApi(upstox_client.ApiClient(configuration))

    try:
        api_response = api_instance.get_put_call_option_chain(
            instrument_key, str(expiry)
        )
        obj = (
            api_response.to_dict()
            if hasattr(api_response, "to_dict")
            else api_response
        )

        if obj.get("status") != "success":
            print("Option chain API returned an unsuccessful response:")
            print(obj)
            return []

        data = obj.get("data", [])
        if not data:
            return []

        lower_bound = spot_price - strike_range
        upper_bound = spot_price + strike_range

        filtered = [
            row
            for row in data
            if lower_bound <= float(row.get("strike_price", 0)) <= upper_bound
        ]

        filtered.sort(key=lambda r: float(r.get("strike_price", 0)))
        return filtered

    except ApiException as e:
        print(f"Exception when calling OptionsApi->get_put_call_option_chain: {e.body}")
        return []
    except Exception as e:
        print(f"Unexpected error fetching option chain: {e}")
        return []


# ---------------------------------------------------------------------------
# Main: returns everything as a dict
# ---------------------------------------------------------------------------
def get_filtered_option_chain(
    instrument_key: str = "NSE_INDEX|Nifty 50",
    strike_range: int = 1000,
    access_token: str | None = None,
):
    """
    Fetch LTP → expiries → nearest expiry → filtered option chain.

    Returns
    -------
    dict
        {
            "instrument_key": str,
            "last_price": float | None,
            "expiries": list[date],
            "nearest_expiry": date | None,
            "strike_range": int,
            "lower_bound": float | None,
            "upper_bound": float | None,
            "option_chain": list[dict],   # filtered strikes
        }
    """
    result = {
        "instrument_key": instrument_key,
        "last_price": None,
        "expiries": [],
        "nearest_expiry": None,
        "strike_range": strike_range,
        "lower_bound": None,
        "upper_bound": None,
        "option_chain": [],
    }

    if not access_token:
        try:
            access_token = fetch_access_token()
        except Exception as exc:
            print(f"Unable to retrieve Upstox access token: {exc}")
            return result

    last_price = get_last_price(
        instrument_key=instrument_key,
        access_token=access_token,
    )
    result["last_price"] = last_price

    expiries = get_expiries(
        instrument_key=instrument_key,
        access_token=access_token,
    )
    result["expiries"] = expiries
    result["nearest_expiry"] = expiries[0] if expiries else None

    if last_price is None or not expiries:
        return result

    spot = float(last_price)
    result["lower_bound"] = spot - strike_range
    result["upper_bound"] = spot + strike_range

    option_chain = get_option_chain(
        instrument_key=instrument_key,
        expiry=expiries[0].isoformat(),
        spot_price=spot,
        access_token=access_token,
        strike_range=strike_range,
    )
    result["option_chain"] = option_chain

    return result


if __name__ == "__main__":
    data = get_filtered_option_chain()
    print(json.dumps(data,indent=4,default=str))


# {
#     "instrument_key": "NSE_INDEX|Nifty 50",
#     "last_price": 25698.9,
#     "expiries": [
#         "2026-12-08",
#         "2026-12-15",
#         "2026-12-22",
#         "2026-12-29",
#         "2027-01-05",
#         "2027-01-25",
#         "2027-02-23",
#         "2027-03-30",
#         "2027-06-29",
#         "2027-09-28",
#         "2027-12-28",
#         "2028-06-27",
#         "2028-12-26",
#         "2029-06-26",
#         "2029-12-24",
#         "2030-06-25",
#         "2030-12-31",
#         "2031-06-24"
#     ],
#     "nearest_expiry": "2026-12-08",
#     "strike_range": 1000,
#     "lower_bound": 24698.9,
#     "upper_bound": 26698.9,
#     "option_chain": [
#         {
#             "expiry": "2026-12-08 00:00:00",
#             "pcr": 71.036,
#             "strike_price": 24700.0,
#             "underlying_key": "NSE_INDEX|Nifty 50",
#             "underlying_spot_price": 25698.9,
#             "call_options": {
#                 "instrument_key": "NSE_FO|42700",
#                 "market_data": {
#                     "ltp": 1054.8,
#                     "volume": 33930,
#                     "oi": 55965.0,
#                     "close_price": 1006.2,
#                     "bid_price": 1050.3,
#                     "bid_qty": 65,
#                     "ask_price": 1057.85,
#                     "ask_qty": 130,
#                     "prev_oi": 46800.0
#                 },
#                 "option_greeks": {
#                     "vega": 4.3786,
#                     "theta": -16.0459,
#                     "gamma": 0.0002,
#                     "delta": 0.9097,
#                     "iv": 29.27,
#                     "pop": 47.7
#                 }
#             },
#             "put_options": {
#                 "instrument_key": "NSE_FO|42701",
#                 "market_data": {
#                     "ltp": 1.9,
#                     "volume": 68585660,
#                     "oi": 3975530.0,
#                     "close_price": 3.95,
#                     "bid_price": 1.95,
#                     "bid_qty": 1300,
#                     "ask_price": 2.05,
#                     "ask_qty": 4810,
#                     "prev_oi": 4194255.0
#                 },
#                 "option_greeks": {
#                     "vega": 0.835,
#                     "theta": -1.7997,
#                     "gamma": 0.0001,
#                     "delta": -0.0119,
#                     "iv": 17.21,
#                     "pop": 1.23
#                 }
#             }
#         },
#         {
#             "expiry": "2026-12-08 00:00:00",
#             "pcr": 328.7727,
#             "strike_price": 24750.0,
#             "underlying_key": "NSE_INDEX|Nifty 50",
#             "underlying_spot_price": 25698.9,
#             "call_options": {
#                 "instrument_key": "NSE_FO|42702",
#                 "market_data": {
#                     "ltp": 1008.35,
#                     "volume": 7475,
#                     "oi": 7150.0,
#                     "close_price": 958.15,
#                     "bid_price": 998.4,
#                     "bid_qty": 130,
#                     "ask_price": 1009.45,
#                     "ask_qty": 130,
#                     "prev_oi": 3250.0
#                 },
#                 "option_greeks": {
#                     "vega": 4.6858,
#                     "theta": -16.975,
#                     "gamma": 0.0002,
#                     "delta": 0.901,
#                     "iv": 28.93,
#                     "pop": 47.51
#                 }
#             },
#             "put_options": {
#                 "instrument_key": "NSE_FO|42703",
#                 "market_data": {
#                     "ltp": 2.5,
#                     "volume": 38049245,
#                     "oi": 2350725.0,
#                     "close_price": 4.7,
#                     "bid_price": 2.2,
#                     "bid_qty": 11830,
#                     "ask_price": 2.5,
#                     "ask_qty": 10335,
#                     "prev_oi": 1423435.0
#                 },
#                 "option_greeks": {
#                     "vega": 1.0351,
#                     "theta": -2.215,
#                     "gamma": 0.0001,
#                     "delta": -0.0153,
#                     "iv": 17.09,
#                     "pop": 1.58
#                 }
#             }
#         }
#     ]
# }