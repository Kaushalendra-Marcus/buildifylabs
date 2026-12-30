from app.services.public_series import _bank, _bank_result, _planet_request, _planet_result, JPL

def test_population_requires_complete_country_indicator_series():
    req = _bank("show a line chart of annual us population from 2019 to 2023 using the world bank.")
    assert req == ("USA", "population", 2019, 2023)
    rows = [{"date": str(y), "countryiso3code": "USA", "indicator": {"id": "SP.POP.TOTL"},
             "country": {"value": "United States"}, "value": 100 + y} for y in range(2023, 2018, -1)]
    out = _bank_result([{},rows], req, "https://api.worldbank.org/", "line")
    assert out.visuals[0].props["labels"] == ["2019", "2020", "2021", "2022", "2023"]
    assert out.visuals[0].props["datasets"][0]["values"][0] == 2119
    rows[1]["value"] = None
    assert _bank_result([{},rows], req, "url", "line") is None
    assert _bank("world bank gdp per capita of india from 2000 to 2010") is None
    assert _bank("world bank canada and us population 2010 to 2018") is None
    assert _bank("world bank life expectancy in japan from 2000 to 2020")[0] == "JPN"


def test_planet_comparison_uses_same_definition_for_followup():
    req = _planet_request("compare mean diameters of earth and venus in km using nasa")
    page = """<table>
        <tr><th>Planet</th><th>Equatorial<br>Radius</th><th>Mean<br>Radius</th></tr>
        <tr><td></td><td>(km)</td><td>(km)</td></tr>
        <tr><td>Earth</td><td>6378.1366</td><td>6371.0084</td></tr>
        <tr><td>Venus</td><td>6051.8</td><td>6051.8</td></tr></table>"""
    out = _planet_result(page, req, "which of these is closest in size to earth?")
    assert "638.4 km smaller" in out.answer
    assert out.web_sources[0].url == JPL
    assert _planet_result(page.replace("Mean","Other"),req,"") is None
    assert _planet_request("compare earth and mars diameter and mass") is None
