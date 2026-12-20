from app import integrations

def test_registry_covers_modules():
    mods={x["module"] for x in integrations.registry()}
    assert {"chat","lit-guide","knowledge-front","food","inspiration","chart","research","figure","polish","translate","openui","prefs","skill"} <= mods

def test_bm25_and_feed_and_extract():
    scores=integrations.bm25_rank("dark matter", ["dark matter halo", "cooking recipe"])
    assert scores[0] > scores[1]
    feed='''<rss version="2.0"><channel><item><title>A</title><link>https://x.test</link><description>hi</description></item></channel></rss>'''
    assert integrations.parse_feed(feed)[0]["title"]=="A"
    assert "hello" in integrations.extract_web_text("<html><body><article><p>hello world this is a long enough article paragraph for extraction testing purposes today.</p></article></body></html>")

def test_recipe_plotly_textcheck():
    html='<script type="application/ld+json">{"@type":"Recipe","name":"Soup","recipeIngredient":["water"],"recipeInstructions":"boil"}</script>'
    assert integrations.extract_recipe(html)["title"]=="Soup"
    assert "plotly" in integrations.plotly_html([{"x":1,"y":2}],"x","y").lower()
    assert integrations.text_check("dose 5 mg [1]","dose 5 mg [1]")["ok"]
    assert not integrations.text_check("dose 5 mg [1]","dose")["ok"]
