"""The two-week kitchen push (Dec 26 2026 to Jan 8 2027): 28 new kitchen tips, two a day.

Kitchen tips are the most-watched videos, so these go out first. Each one leads to a product the
owner already links to on Amazon, says plainly that he earns from it, and never claims he tested it.
Plain data only: nothing here makes or posts a video.
"""
import datetime

START = datetime.date(2026, 12, 26)
END = datetime.date(2027, 1, 8)
SECOND_HOUR = 16            # the second video of the day is made after 4 PM Pacific
FIRST_SHARE = (10, 30)      # the first is made overnight and shared on TikTok and Pinterest at 10:30 AM

# The owner's own Amazon links, by product.
SHOP = {
    "frother": "https://link.amazon/B05zePdvb", "scale": "https://link.amazon/B0d5rF1xL",
    "chopper": "https://link.amazon/B03GNXrxi", "lids": "https://link.amazon/B0bA9GFGq",
    "opener": "https://link.amazon/B0bLFp2px", "bags": "https://link.amazon/B02zYnAbH",
    "sealer": "https://link.amazon/B00xkZkHo", "light": "https://link.amazon/B0f1L8fHo",
}
END_LINE = "Follow 4your Good Health for more kitchen tips."

# From tip 45 on, the owner asked to try four rules from a creator's Shorts results (Dec 26 2026):
# the first picture and words show the problem, the first line is about the viewer, something moves
# in every shot, and no line only explains. Half of these tips also stop on the last step, without
# the follow line, so the scoreboard can compare the two halves.
# (day, product, topic, cover, spoken lines, four footage searches, caption, keywords)
# Three spoken lines get END_LINE added. Four spoken lines have no follow line.
_TIPS = [
 (43, "chopper", "Freeze chopped onions for busy nights", "Chop once",
  ["Stop chopping an onion every single night.", "Chop three at once and freeze them flat in a bag.",
   "A vegetable chopper makes it quick. Then cook them straight from frozen."],
  ["chopping onion", "diced onion", "frozen vegetables", "cooking onions pan"],
  "Chop onions once, freeze them flat, and cook straight from frozen.", ["onion", "freeze"]),
 (44, "lids", "Cover half a melon without plastic wrap", "No plastic wrap",
  ["Still fighting with plastic wrap?", "A silicone stretch lid pulls snug over a bowl or half a melon.",
   "Wash it, dry it, and use it again tomorrow."],
  ["sliced melon", "food storage bowls", "washing dishes", "open fridge food"],
  "Silicone stretch lids cover bowls and cut fruit, then wash up to use again.", ["lid", "melon"]),
 (45, "scale", "Stop dirtying measuring cups", "Too many dishes?",
  ["You just dirtied five measuring cups for one cake.", "Put your bowl on a kitchen scale and press the zero button.",
   "Pour in the flour. Press zero again.", "Add the sugar to the same bowl. Now there is one bowl to wash."],
  ["dirty dishes sink", "kitchen scale", "pouring flour bowl", "mixing batter"],
  "One bowl, one kitchen scale. Press zero between ingredients and skip the measuring cups.", ["scale", "bowl"]),
 (46, "bags", "Freeze soup flat to save space", "Freezer full?",
  ["Your freezer is stuffed, and your soup is the reason.", "Cool the soup, then pour it into a freezer bag.",
   "Squeeze out the air and lay the bag flat.", "Once it is frozen, stand the bags up like books on a shelf."],
  ["full freezer", "pouring soup", "freezer food", "bowl of soup"],
  "Freeze soup flat in bags, then stand the bags up like books.", ["soup", "flat"]),
 (47, "frother", "Coffee shop foam at home", "Paying for foam?",
  ["You keep paying extra for foam you can make at home.", "Warm the milk, then hold a small frother just under the surface.",
   "A few seconds makes the foam. Pour it over your coffee."],
  ["barista pouring milk", "milk frother", "latte foam", "drinking coffee home"],
  "Warm milk, a small handheld frother, and your coffee gets its foam at home.", ["milk", "coffee"]),
 (48, "sealer", "Keep cheese from drying out", "Dried-out cheese?",
  ["Your cheese is drying out in the fridge right now.", "Slip the block into a vacuum bag.",
   "Pull the air out with a handheld vacuum sealer.", "Put it back in the fridge, ready for the next slice."],
  ["cheese block", "slicing cheese", "vacuum sealed food bag", "open fridge food"],
  "Less air around the cheese, less drying out. Keep it in the fridge.", ["cheese", "air"]),
 (49, "opener", "Run hot water on a stuck lid", "Lid won't move?",
  ["You twisted that jar until your hand hurt.", "Hold just the metal lid under hot tap water for half a minute.",
   "Dry it, grip it with a rubber jar opener, and twist."],
  ["opening jar lid", "hot water tap", "jar lid kitchen", "kitchen jars pantry"],
  "Stuck metal lid? Hot tap water first, then a good grip.", ["jar", "hot"]),
 (50, "light", "Light up a dark pantry", "Bought it twice?",
  ["You bought that spice twice because you could not see it.", "Stick a motion light inside the pantry or cabinet.",
   "Open the door and it turns on. No wiring needed."],
  ["messy kitchen", "led light kitchen", "kitchen cabinet open", "spice jars"],
  "A stick-on motion light shows you what is hiding in the pantry.", ["pantry", "light"]),
 (51, "bags", "Save vegetable scraps for broth", "Don't toss it",
  ["You just threw away tomorrow's soup.", "Keep onion ends, carrot peels, and celery tops in a freezer bag.",
   "When it is full, simmer the clean scraps in water, then strain."],
  ["vegetable peels", "peeling carrots", "soup broth pot", "straining soup"],
  "Clean vegetable scraps go in a freezer bag until there is enough for broth.", ["freezer", "scraps"]),
 (52, "chopper", "Salad prep in one bowl", "Too much chopping?",
  ["You skip the salad because the chopping takes forever.", "Press cucumber, peppers, and onion through a vegetable chopper.",
   "Tip it all into one bowl. Mind the blades.", "Dress it and eat. There is one tool to wash."],
  ["tired woman kitchen", "cucumber slicing", "fresh salad bowl", "eating salad"],
  "Cucumber, peppers and onion through a chopper, straight into the bowl.", ["salad", "chopper"]),
 (53, "scale", "Split ground meat evenly", "Uneven burgers?",
  ["Your burgers never finish cooking at the same time.", "Weigh the meat on a kitchen scale before you shape it.",
   "Make every patty the same weight so they cook more evenly. Then wash up well."],
  ["smoking grill burgers", "ground beef", "raw burger patties", "homemade burger"],
  "Weigh each burger first. Same size means more even cooking.", ["weigh", "burger"]),
 (54, "lids", "Stop the microwave splatter", "Splatter again?",
  ["You are scrubbing the microwave again.", "Next time, cover the bowl before you heat it.",
   "Leave a gap so the steam gets out.", "Use a lid marked microwave safe, and lift it away from your face."],
  ["cleaning microwave", "leftovers bowl", "steaming food bowl", "microwave kitchen"],
  "Cover the bowl, leave a gap for steam, and use a lid marked microwave safe.", ["microwave", "cover"]),
 (55, "sealer", "Pack freezer meat in dinner sizes", "Wasting meat?",
  ["You are throwing out meat you already paid for.", "Split the family pack into one-dinner bags the day you buy it.",
   "Pull the air out, write the date, and freeze it."],
  ["raw chicken", "grocery shopping meat", "freezer food", "family dinner"],
  "Split the family pack into dinner-size bags, take out the air, date it, freeze it.", ["meat", "freeze"]),
 (56, "frother", "Mix hot cocoa without lumps", "Lumpy cocoa?",
  ["Your hot cocoa is full of lumps again.", "Put a splash of warm milk on the powder first.",
   "Blend it smooth with a handheld frother.", "Pour in the rest of the milk and sip."],
  ["cocoa powder", "pouring milk", "milk frother", "drinking hot chocolate"],
  "A splash of milk and a handheld frother take the lumps out of cocoa.", ["cocoa", "milk"]),
 (57, "bags", "Freeze herbs in olive oil", "Herbs going bad?",
  ["Your parsley is turning to mush in the fridge.", "Chop it and drop it in an ice cube tray.",
   "Cover it with olive oil and freeze it right away.", "Keep the cubes in a freezer bag. Drop one in a hot pan."],
  ["wilted herbs", "cutting herbs", "olive oil pouring", "cooking pan vegetables"],
  "Chopped herbs plus olive oil in an ice cube tray. Keep the cubes frozen.", ["parsley", "olive oil"]),
 (58, "light", "Light for the counter you cook on", "Working in shadow?",
  ["You are chopping in your own shadow.", "Look up. The light is behind you.",
   "Stick a small light under the cabinet, over the board.", "Now you can see the whole counter, and your fingers."],
  ["dark kitchen", "kitchen ceiling light", "kitchen counter light", "chopping vegetables cutting board"],
  "Put a small stick-on light under the cabinet, over the cutting board.", ["counter", "light"]),
 (59, "opener", "Break the seal on a new jar", "Jar won't budge?",
  ["Your brand-new jar will not budge.", "Turn it over and pat the bottom with your palm.",
   "Flip it back and grab the lid with a rubber grip.", "Now twist. That pop is the seal letting go."],
  ["glass jar food", "jar lid kitchen", "hands opening jar", "pasta sauce jar"],
  "Pat the bottom of a new jar with your palm, then use a rubber grip.", ["jar", "seal"]),
 (60, "chopper", "Hide vegetables in pasta sauce", "Picky eater?",
  ["Your picky eater left every vegetable on the plate.", "Chop carrots, peppers, and zucchini very small with a vegetable chopper.",
   "Simmer them soft in the pasta sauce, then serve."],
  ["child refusing vegetables", "chopping carrots", "pasta sauce cooking", "family eating pasta"],
  "Chop the vegetables small and simmer them soft in the sauce.", ["sauce", "vegetable"]),
 (61, "scale", "Weigh coffee for a steadier cup", "Weak coffee?",
  ["Your coffee was strong Monday and weak Tuesday.", "Put the scoop away.",
   "Weigh your grounds on a kitchen scale.", "Write that number down and use it every morning."],
  ["pouring coffee", "coffee scoop", "coffee grounds", "drinking coffee home"],
  "Weigh your coffee grounds once, write it down, and repeat.", ["coffee", "weigh"]),
 (62, "lids", "Save the open can", "Half a can left?",
  ["You just put an open can in the fridge.", "Move the food out of the can and into a small bowl.",
   "Stretch a silicone lid over the top and put it back in the fridge."],
  ["open fridge", "canned beans", "food storage bowls", "beans bowl"],
  "Move leftovers out of the open can, cover the bowl, and refrigerate.", ["can", "lid"]),
 (63, "bags", "Freeze ripe bananas for smoothies", "Brown bananas?",
  ["You are about to throw out good bananas.", "Peel them, slice them, and freeze the pieces on a tray.",
   "Then move them to a freezer bag. Use a handful for smoothies or banana bread."],
  ["ripe bananas", "slicing banana", "smoothie blender", "banana bread"],
  "Peel, slice, freeze, then bag. Ready for smoothies or banana bread.", ["banana", "freeze"]),
 (64, "sealer", "Stop freezer burn on bread", "Icy bread?",
  ["Your frozen bread is covered in ice again.", "Slice the loaf before it goes in the freezer.",
   "Take the air out of the bag with a vacuum sealer.", "Pull out one slice at a time and toast it."],
  ["bread loaf", "sliced bread", "vacuum sealed food bag", "toast breakfast"],
  "Slice bread before freezing, take the air out, and grab a slice at a time.", ["bread", "air"]),
 (65, "frother", "Shake up a salad dressing fast", "Dressing splits?",
  ["Your salad dressing split before you could pour it.", "Add a spoon of mustard to the oil and vinegar.",
   "Blend it in a tall cup with a small handheld frother."],
  ["oil vinegar", "mustard spoon", "salad dressing", "fresh salad bowl"],
  "A spoon of mustard helps oil and vinegar hold. Blend in a tall cup.", ["oil", "mustard"]),
 (66, "chopper", "Soup night prep on Sunday", "Too tired to cook?",
  ["You will be too tired to cook on Wednesday.", "So on Sunday, run onion, celery, and carrots through a vegetable chopper.",
   "Freeze them together in one bag.", "On Wednesday, tip the bag into the soup pot."],
  ["tired woman kitchen", "chopping celery", "meal prep", "cooking soup pot"],
  "Chop onion, celery and carrots on Sunday. Freeze the mix for soup night.", ["celery", "soup"]),
 (67, "opener", "One rubber grip, many jobs", "Slippery bottle?",
  ["Your hands are wet and the bottle cap will not turn.", "Get a grip with a rubber jar opener, then twist.",
   "Next, lay it under your mixing bowl to stop it sliding."],
  ["opening bottle cap", "wet hands kitchen", "mixing bowl kitchen", "kitchen counter jars"],
  "A rubber jar opener also grips bottle caps and steadies a bowl.", ["grip", "bottle"]),
 (68, "scale", "Bake cookies the same size", "Burnt edges?",
  ["Half your cookies burnt and half are still raw.", "Weigh each ball of dough on a kitchen scale.",
   "Make them all match, and the tray finishes together."],
  ["cookies oven", "cookie dough", "baking cookies", "fresh baked cookies"],
  "Weigh each ball of cookie dough so the whole tray finishes together.", ["cookies", "weigh"]),
 (69, "lids", "Cover rising dough the easy way", "Dry dough?",
  ["Your bread dough is drying out while it rises.", "Stretch a big silicone lid over the bowl.",
   "It fits snug, so the top stays soft.", "Bake the bread, wash the lid, and use it again."],
  ["bread dough bowl", "kneading dough", "rising dough", "fresh baked bread"],
  "Cover rising dough with a stretch lid so the top stays soft.", ["dough", "lid"]),
 (70, "bags", "Label the freezer bag before you fill it", "Mystery bag?",
  ["You have a frozen bag in there and no idea what it is.", "Next time, grab a marker before the food.",
   "Label the empty freezer bag with the name and the date.", "Then fill it, seal it, and freeze it flat."],
  ["freezer food", "marker writing", "meal prep containers", "organized fridge"],
  "Write the food and date on the freezer bag before you fill it.", ["label", "freezer"]),
]
TAGS = ["#kitchenhacks", "#kitchentips", "#cookingtips", "#homehacks"]
DAYS = tuple(row[0] for row in _TIPS)
LINKS = {row[0]: SHOP[row[1]] for row in _TIPS}
RULES_FROM = 45
NO_ENDING = tuple(row[0] for row in _TIPS if len(row[4]) == 4)
TESTED = tuple(day for day in DAYS if day >= RULES_FROM)


def spoken(lines):
    return lines if len(lines) == 4 else [*lines, END_LINE]


STOCK = {day: (cover, spoken(lines), searches, caption)
         for day, _, _, cover, lines, searches, caption, _ in _TIPS}
# The same shape as the plan's own rows, so every existing check and page reads them.
ROWS = [(day, "kitchen", "quick_tip", topic, lines[0], cover, keywords,
         [(line, search, cover) for line, search in zip(spoken(lines), searches)], caption, TAGS)
        for day, _, topic, cover, lines, searches, caption, keywords in _TIPS]


def on(date):
    return START <= date <= END
