"""Everyday English words, for labels (Ask, 2026-11-24). A label is a name a person gives a thing: the household
book's name, a set-aside, the name given to a row or a rule. It is not a person's name, and its words are the words
people ask with: a household book named "Family Finances" turned "our finances" into "our [name]". So the exact pass
matches a label as a whole and, alone, only the words in it that aren't everyday words ("Alex" in "Alex and Sam's
Finances"), and leaves out a label made only of everyday words ("Vacation"); fingerprint._forms does this for an
identifier with label=True.

EVERYDAY is hand-made: the common words of English and of household money. A word that is also a common first name or
surname ("Grace", "Hunter", "Brown", "Bill") is in NAMES and is never everyday, so a label that holds a person's name
keeps it matched, at the cost of matching that word in a question. A surname that is an everyday word but isn't in
NAMES ("Best") is matched in a label only as part of the whole label; Privacy lists it as a miss. People's own names
(members, children, contacts, a parent book's name) never use this list: every part of theirs is matched alone."""
from __future__ import annotations

from functools import lru_cache

from steward_boundary.vocab import GENERIC_WORDS

EVERYDAY = frozenset("""
a about above across after afterwards again against ago ahead all almost alone along already also although always am
among amongst an and another any anybody anyone anything anyway anywhere apart are around as aside at away back
backwards be became because become becomes been before beforehand behind being below beneath beside besides between
beyond both but by can cannot could did do does doing done down during each either else elsewhere enough even ever
every everybody everyone everything everywhere except few for former formerly forth from further furthermore had has
have having he hence her here hers herself him himself his how however i if in indeed inside instead into is it its
itself just later least less lest like likewise many me meanwhile might mine more moreover most mostly much must my
myself near nearly neither never nevertheless next no nobody none nonetheless nor not nothing now nowhere of off often
on once one only onto or other others otherwise ought our ours ourselves out outside over own per perhaps please quite
rather really same several shall she should since so some somebody someone something sometime sometimes somewhat
somewhere soon still such than that the their theirs them themselves then there thereafter thereby therefore these
they this those though through throughout thru thus to together too toward towards under underneath unless unlike
until up upon us very via was we were what whatever when whenever where whereas wherever whether which while who
whoever whole whom whose why with within without would yet you your yours yourself yourselves
yes ok okay etc vs plus minus versus
zero two three four five six seven eight nine ten eleven twelve thirteen fifteen twenty thirty forty fifty sixty
seventy eighty ninety hundred hundreds thousand thousands million millions billion half halves quarter quarters
third thirds fourth fifth sixth tenth once twice double triple single dozen couple pair few dozens
day days daily week weeks weekly weekday weekdays weekend weekends fortnight biweekly bimonthly quarterly annual
annually yearly decade decades century today tomorrow yesterday tonight morning mornings noon afternoon evening
evenings night nights midnight time times date dates dated hour hours minute minutes moment future past present
current currently recent recently later early late latest earlier soonest someday forever season seasons seasonal
spring summer fall autumn winter holiday holidays christmas xmas easter thanksgiving halloween hanukkah passover diwali
ramadan eid valentine valentines birthday birthdays anniversary anniversaries vacation vacations break breaks trip
trips getaway
money monies cash finance finances financial financially fiscal budget budgets budgeting budgeted expense expenses
expensive spend spends spending spent cost costs costly price priced pricing cheap affordable payment payments pay
pays paid paying payday paycheck paychecks payroll bill bills billing debt debts loan loans lending lend borrow
borrowing borrowed mortgage mortgages rent rental rentals lease tax taxes taxed taxable income incomes salary salaries
wage wages earnings earn earned earning bonus bonuses raise raises commission tips tip refund refunds rebate rebates
cashback reward points miles save saves saved saving saver invest invested investing investor investment portfolio
stock stocks shares share dividend dividends gain gains loss losses return returns growth grow growing interest rate
rates apr apy fee fees charge charges charged balance balances statement statements ledger ledgers record records
books bookkeeping tracker tracking track spreadsheet sheet sheets list lists log logs notes note summary summaries
report reports overview dashboard plan plans planned planning planner goal goals target targets milestone milestones
reserve reserves emergency emergencies rainy nest egg buffer cushion wealth worth net asset assets liability
liabilities debit check cheque banking deposit deposits withdraw withdrawal withdrawals transfer transfers allowance
allowances gift gifts gifting donation donations donate charity charities tithe tithing giving premium premiums claim
claims benefit benefits coverage deductible copay pension pensions college university tuition school schools
schooling education student students loan lessons tutoring camp camps childcare daycare babysitter babysitting
nanny medical medicine medicines dental dentist doctor doctors hospital clinic pharmacy prescription prescriptions
therapy vision glasses braces surgery hearing wellness care caregiving car auto autos vehicle vehicles truck trucks
van suv motorcycle bike bikes boat gas gasoline fuel diesel parking toll tolls transit bus train taxi rideshare
commute commuting registration repair repairs maintenance service servicing upkeep tires oil
utility utilities electric electricity water sewer trash garbage recycling heating cooling power energy internet
wifi phone phones mobile cell cable streaming subscription subscriptions membership memberships dues app apps
software
grocery groceries food foods dining dine restaurant restaurants takeout delivery coffee coffees tea lunch lunches
dinner dinners breakfast brunch snack snacks meal meals drinks drink bar bars pizza
travel traveling travelling flight flights airfare hotel hotels lodging cruise cruises tour tours
clothes clothing shoes apparel shopping shop shops store stores purchase purchases buy buys buying bought order
orders amazon online
household households home homes house housing apartment apartments condo flat property properties land lot room
rooms kitchen bathroom bedroom garage roof yard garden gardening lawn pool furniture appliance appliances decor
renovation renovations remodel improvement improvements project projects supplies tools cleaning cleaner laundry
moving storage security alarm
pet pets dog dogs cat cats puppy kitten vet grooming
baby babies toddler teen teens adult adults wedding weddings honeymoon funeral funerals party parties celebration
celebrations event events shower graduation
fun entertainment hobby hobbies sport sports gym fitness yoga golf music movie movies film films game games gaming
toy toys book concert concerts tickets ticket theater show shows
stuff thing things misc miscellaneous various general extra extras spare petty sinking slush fun pocket mad
everything everyday regular recurring irregular occasional unexpected unplanned big small large huge tiny little
major minor main primary secondary basic basics essential essentials necessary needs wants luxury luxuries
discretionary fixed variable flexible total totals overall gross net sum subtotal average estimate estimated actual
budgeted projected expected planned unplanned upcoming due overdue past
life living lifestyle family families people person folks men man women woman friend friends neighbor neighbors
relatives relative parents grandparents grandkids grandchildren children baby nephew niece cousin cousins
in-laws inlaws stepson stepdaughter fiance fiancee boyfriend girlfriend roommate roommates guest guests
old older oldest new newer newest young younger youngest good better best great bad worse worst high higher highest
low lower lowest long longer longest short shorter full empty free fixed safe safer secure private public local
personal shared common together joint mutual combined separate own individual simple easy hard real true sure ready
open closed active inactive important special smart better nice happy healthy wise
make makes made making get gets got getting go goes going went gone take takes taking took taken give gives gave
given keep keeps keeping kept let lets put puts set sets setting see sees seen look looks looking know knows knew
known think thinks thought want wants wanted need needed needing use uses used using help helps helped helping work
works worked working run runs running sell sells selling sold own owns owned owe owes owed manage manages managed
managing build builds building built cut cuts cutting reduce reduces reducing reduction reductions lower lowering
increase increases increasing decrease decreases decreasing improve improves improving optimize optimizes
optimizing optimization optimizations recommend recommends recommended recommendation recommendations suggest
suggests suggestion suggestions advice advise tip start starts started starting stop stops stopped change changes
changed changing move moves moved ask asks asked question questions answer answers review reviews reviewed check
checks checked compare comparison afford stay stays split splits cover covers covered
our we us ours mine yours theirs his hers
fund funds account accounts savings checking credit card cards bank union trust retirement plan brokerage
""".split())

# Words that are also common first names or surnames: never everyday, so a label keeps them matched.
NAMES = frozenset("""
will bill billy bob rob robin rose rosie mark grace hope joy faith charity patience prudence mercy honor chance chase
hunter penny sterling rich frank earl duke king prince princess dean pat sue jack jay ray rex max art bud chip chuck
dick don drew gene guy hank jean jewel jo ken kit lance lee les lily ivy iris daisy heather holly hazel jasmine olive
ruby pearl amber crystal dawn eve faye fern flora gale ginger harmony haven heath jade jasper liberty lyric melody
misty nova paige page river rivers rain sky skye sage sandy savannah scarlett sierra star storm stormy summer summers
autumn winter winters sunny trinity victory violet willow wren carol christian destiny ebony felicity glory honey
kay lacy lark lynn marina marshall mason miles mo noble norman ocean parker pierce porter rocky rusty sonny spike
stone stones ted trip tripp ty wade ward warren wes wolf woody
baker banks bell bishop black booth bowman brand brewer bridges brooks brown bush butler cannon carpenter carter
chambers church clay cole collier cook cooper crane cross dove drake fields field finch fish fisher fletcher ford
forest foster fox frost fuller gardner gates gill glass gold golden goode grant gray grey green greene hall hardy
hart hawk hays heart hill hills holmes hood house hunt joy keen knight lamb lane law long little lord love lowe mann
marsh mayor mill miller mills moon moody moss nash newman oak oakes palmer park parks parsons payne pike pine piper
pope potter powers price pride reed rock ross rush salmon sharp shepherd shields short silver skinner slater small
smart smith snow sparks spear spencer stark steel strong swan sweet swift taylor temple thorn tower tucker turner
vale wall walls ware waters weaver webb wells white whitehead wild wilde wise wood woods wright young
""".split())


def _stems(t: str) -> tuple[str, ...]:
    """The word and its singular, read simply: "finances", "finance"; "parties", "party"; "taxes", "tax"."""
    out = [t]
    if len(t) > 3 and t.endswith("ies"):
        out.append(t[:-3] + "y")
    if len(t) > 3 and t.endswith("es"):
        out.append(t[:-2])
    if len(t) > 2 and t.endswith("s"):
        out.append(t[:-1])
    return tuple(out)


@lru_cache(maxsize=65_536)
def everyday(token: str) -> bool:
    """Whether a token (canonical: lowercase, as fingerprint.tokens gives it) names nobody inside a label: one letter,
    a number of 4 digits or fewer, a generic word (vocab.GENERIC_WORDS), or an everyday word that isn't also a name."""
    if len(token) == 1 or (token.isdigit() and len(token) <= 4) or token in GENERIC_WORDS:
        return True
    stems = _stems(token)
    if any(s in NAMES for s in stems):
        return False
    return any(s in EVERYDAY or s in GENERIC_WORDS for s in stems)


def all_everyday(toks: list[str]) -> bool:
    """True when every token of a label is everyday: "family finances", "vacation", "grandma s care"."""
    return all(everyday(t) for t in toks)
