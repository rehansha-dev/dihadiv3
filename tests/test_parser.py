"""Unit tests for the Dihadi work utterance parser and fair-wage calculator."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from parser import calculate_fair_wage, parse_work_text


def test_code_mixed_hindi():
    res = parse_work_text("Aaj Sharma ke yahan 8 ghante painting ka kaam kiya 600 rupaye")
    assert res["employer"] == "Sharma"
    assert res["hours"] == 8
    assert res["amount"] == 600
    assert res["skill"] == "painter"


def test_number_words():
    res = parse_work_text("Worked eight hours for Sharma, six hundred rupees")
    assert res["employer"] == "Sharma"
    assert res["hours"] == 8
    assert res["amount"] == 600


def test_compound_amounts():
    res = parse_work_text("Worked 8 hours for Verma, two hundred fifty rupees")
    assert res["employer"] == "Verma"
    assert res["hours"] == 8
    assert res["amount"] == 250


def test_devanagari_digits():
    res = parse_work_text("शर्मा के यहाँ ८ घंटे काम ६०० रुपये")
    assert res["employer"] == "शर्मा"
    assert res["hours"] == 8
    assert res["amount"] == 600


def test_english_standard():
    res = parse_work_text("Today I worked 8 hours for Sharma, 600 rupees")
    assert res["employer"] == "Sharma"
    assert res["hours"] == 8
    assert res["amount"] == 600

    res_qty_first = parse_work_text("Today I worked for eight hours with Sharma, 600 rupees")
    assert res_qty_first["employer"] == "Sharma"
    assert res_qty_first["hours"] == 8
    assert res_qty_first["amount"] == 600

    res_mr = parse_work_text("I worked 10 hours for Mr. Sharma, 1,200 rupees")
    assert res_mr["employer"] == "Mr. Sharma"
    assert res_mr["hours"] == 10
    assert res_mr["amount"] == 1200

    res_bare = parse_work_text("Sharma 8 hours 600 rupees")
    assert res_bare["employer"] == "Sharma"
    assert res_bare["hours"] == 8
    assert res_bare["amount"] == 600


def test_half_day_with_skill():
    res = parse_work_text("Half day painter for Verma, 400 rupees")
    assert res["employer"] == "Verma"
    assert res["hours"] == 4
    assert res["amount"] == 400
    assert res["skill"] == "painter"


def test_missing_amount():
    res = parse_work_text("Worked 8 hours for Sharma")
    assert res["employer"] == "Sharma"
    assert res["hours"] == 8
    assert res["amount"] is None


def test_names_containing_number_words():
    res_das = parse_work_text("Worked eight hours for Das, 600 rupees")
    assert res_das["employer"] == "Das"
    assert res_das["hours"] == 8
    assert res_das["amount"] == 600

    res_ekta = parse_work_text("Worked 6 hours for Ekta, five hundred rupees")
    assert res_ekta["employer"] == "Ekta"
    assert res_ekta["hours"] == 6
    assert res_ekta["amount"] == 500


def test_telugu():
    res = parse_work_text("Raju daggara 8 gantalu pani 600 rupayalu")
    assert res["employer"] == "Raju"
    assert res["hours"] == 8
    assert res["amount"] == 600

    res_script = parse_work_text("ఈ రోజు రాజు దగ్గర ఎనిమిది గంటలు పెయింటర్ పని ఆరు వందలు రూపాయలు")
    assert res_script["employer"] == "రాజు"
    assert res_script["hours"] == 8
    assert res_script["amount"] == 600
    assert res_script["skill"] == "painter"

    res_gari = parse_work_text("నేను ఈరోజు శర్మ గారి దగ్గర 8 గంటలు పని చేశాను ఆరువందలు")
    assert res_gari["employer"] == "శర్మ"
    assert res_gari["hours"] == 8
    assert res_gari["amount"] == 600


def test_tamil():
    res = parse_work_text("இன்று ராஜு கிட்ட எட்டு மணி நேரம் பெயிண்ட் வேலை அறுநூறு ரூபாய்")
    assert res["employer"] == "ராஜு"
    assert res["hours"] == 8
    assert res["amount"] == 600
    assert res["skill"] == "painter"

    res_sandhi = parse_work_text("நான் சர்மாவிடம் 8 மணி நேரம் வேலை செய்தேன் ரூ. 700")
    assert res_sandhi["employer"] == "சர்மா"
    assert res_sandhi["hours"] == 8
    assert res_sandhi["amount"] == 700

    res_sandhi2 = parse_work_text("ரமேஷிடம் 6 மணி நேரம் வேலை 500 ரூபாய்")
    assert res_sandhi2["employer"] == "ரமேஷ்"
    assert res_sandhi2["hours"] == 6
    assert res_sandhi2["amount"] == 500

    res_half = parse_work_text("Raju kitta arai naal velai 400 roobai")
    assert res_half["employer"] == "Raju"
    assert res_half["hours"] == 4
    assert res_half["amount"] == 400


def test_marathi_and_bengali():
    res_mr = parse_work_text("आज शर्मा कडे ८ तास काम ६०० रुपये")
    assert res_mr["employer"] == "शर्मा"
    assert res_mr["hours"] == 8
    assert res_mr["amount"] == 600

    res_bn = parse_work_text("আজ রাজু কাছে ৮ ঘণ্টা কাজ ৬০০ টাকা")
    assert res_bn["employer"] == "রাজু"
    assert res_bn["hours"] == 8
    assert res_bn["amount"] == 600


def test_empty_input():
    res = parse_work_text("   ")
    assert res == {"employer": "", "hours": None, "amount": None, "skill": ""}


def test_wrong_direction_statement():
    res = parse_work_text("I gave Mehta 100")
    assert res["amount"] is None
    assert res["hours"] is None


def test_fair_wage_calculation():
    below = calculate_fair_wage("painter", 8, 600)
    assert below["low"] == 700
    assert below["high"] == 900
    assert below["below_range"] is True

    half_day_ok = calculate_fair_wage("painter", 4, 400)
    assert half_day_ok["low"] == 350
    assert half_day_ok["high"] == 450
    assert half_day_ok["below_range"] is False
