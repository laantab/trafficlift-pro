"""Tips whose videos are already made and that the owner asked to put in the daily rotation (Dec 26 2026).

The scoreboard picks these like any other tip. When one comes up, its finished video goes out as it is
and nothing new is rendered. Plain data only: nothing here makes or posts a video.
"""
_TAG = "keepitreal039-20"
_ROWS = [
 # (day, job, category, topic, cover, four spoken lines, four footage searches, caption, hashtags, keywords)
 (71, "03a842098bca4200b1d3e62d32fdb001", "kitchen", "Slicing vegetables is oddly relaxing", "Oddly relaxing",
  ["Watch this. It's oddly relaxing.", "Cutting them all by hand can take a while.",
   "A vegetable slicer does it quickly. Keep your fingers away from the blade.",
   "What would you slice first? Tell 4your Good Health."],
  ["slicing pickles", "cutting carrots", "cucumber grating", "vegetable salad"],
  "Would you use one of these?",
  ["#kitchengadgets", "#satisfying", "#kitchentips", "#mealprep"], ["slicer"]),
 (72, "80182499a94b4ca0992b9bb2de19bcc1", "kitchen", "Save a burnt pan with baking soda", "Burnt pan?",
  ["Don't throw that burnt pan out yet.",
   "For stainless steel, add water and two spoons of baking soda. Simmer ten minutes.",
   "Turn off the heat, let it cool all the way, then scrub.",
   "Got a pan like this? 4your Good Health has more easy fixes."],
  ["dirty dishes sink", "boiling water steel pot", "washing plates", "clean kitchen"],
  "Save this for your next burnt dinner. For stainless steel pans.",
  ["#cleaninghacks", "#kitchenhacks", "#cleaningtips", "#homehacks"], ["pan", "baking soda"]),
 (73, "34337c8ca96b40308642ee2932a1d216", "health", "Three easy ways to flavor plain water", "Plain water?",
  ["Tired of plain water? Try one of these.", "Lemon and mint. Fresh and simple.",
   "Berries and lime, or cucumber and orange. No added sugar.",
   "Lemon or berries? 4your Good Health wants to know."],
  ["pouring lemonade", "pouring water glass", "blueberries glass", "drinking glass water"],
  "Which one would you try first?",
  ["#fruitwater", "#healthyliving", "#healthyhabits", "#drinkmorewater"], ["water"]),
 (74, "d6ad1405768e427e89353ab60c6edc9e", "family", "One basket for every phone at dinner", "Phones at dinner?",
  ["Try this at dinner tonight.", "Put one basket by the table. Every phone goes in. Parents too.",
   "Just twenty minutes to eat and talk.",
   "Could your family do it? Try it tonight with 4your Good Health."],
  ["woman using phone", "smartphone on table", "girl at table", "family dinner"],
  "From the author of Parenting in a Digital Age.",
  ["#parentingtips", "#familytime", "#screentime", "#familydinner"], ["phone", "dinner"]),
]
DAYS = tuple(row[0] for row in _ROWS)
JOBS = {row[0]: row[1] for row in _ROWS}
# The owner's own links for the thing in the tip. The burnt pan names no product, so it carries none.
LINKS = {71: "https://link.amazon/B03GNXrxi", 73: "https://www.amazon.com/dp/B09FPXGLGF?tag=" + _TAG}
PRODUCTS = {74: "Parenting in a Digital Age"}
STOCK = {day: (cover, lines, searches, caption)
         for day, _, _, _, cover, lines, searches, caption, _, _ in _ROWS}
ROWS = [(day, category, "quick_tip", topic, lines[0], cover, keywords,
         [(line, search, cover) for line, search in zip(lines, searches)], caption, tags)
        for day, _, category, topic, cover, lines, searches, caption, tags, keywords in _ROWS]
