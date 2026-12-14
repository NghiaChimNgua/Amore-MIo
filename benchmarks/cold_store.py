"""The made-up case of the delegation benchmark (delegation.py): four sources, one question and the answer key.

The towns, the people and every number are invented, so no model can know the answer without reading the sources.
Every value of the key is in exactly one place of the pack; tests/test_delegation.py checks that.
"""

from __future__ import annotations

RULES = """Memo: how the board will decide
Velloway Growers needs one cold store for the apples and pears of its members. The board compares three towns: Orvane, Kestmoor and Tillbrek. There is one dossier for each town. This memo says how the board will choose, so that nobody can change the rules after seeing the figures.
First limit: the store must hold at least 2,400 tonnes. Second limit: a loaded truck must reach the store from the farms' depot in at most 60 minutes. A town that misses one of the two limits is out, however cheap it is.
Among the towns that remain, the lowest first-year cost wins. The first-year cost is twelve monthly rents, plus the energy for one year, plus the single payment for the grid connection. The store will use 900 MWh in its first year. Nothing else counts: not staff, not repairs, not what the town might pay towards the opening.
The board has talked about other points as well: the look of the buildings, the mood in the town councils, the chance to sell fruit at the door, and the wish of some members to stay near the old packing house. These points may be mentioned in the report, but they do not change the order of the towns. The same is true of costs that come later, such as a rent that rises or an energy contract that ends. The board knows that this is a simple rule. It prefers a simple rule that everybody can check.
Where two passages of a dossier disagree, the measured value counts and not the estimate. The report to the members must name the disagreement and give both values. A figure that its author has withdrawn must not be used.
The members' meeting of 14 March agreed to look for a site. Of the 212 members who may vote, 187 came. How many of them voted in favour is in the minutes. The secretary keeps the minutes, and they are not part of this pack."""

ORVANE = """Dossier: Orvane
Orvane lies on the north bank of the Sarn, where the valley road meets the old railway. The town has 11,300 inhabitants, two schools and a market on Thursdays. For years the council has wanted a food business on the quay, and it has set aside a plot of 1.9 hectares next to the former tannery.
The building on the plot went up in 1987 as a dairy store and was insulated again in 2019. The roof is sound. The floor of the east bay slopes a little towards the drain, which the surveyor calls harmless. Racks for pallets are in place. The doors are 2.8 metres wide, less than the 3.4 metres that most new stores have, so a driver needs more care than usual.
The surveyor also looked at the land around the building. The plot has room for a wash place and for the parking of 16 cars. A strip of 4 metres along the water has to stay open, because the public path runs there. The soil was cleaned when the tannery closed, and the certificate is in the council's archive. The surveyor found no sign of flooding inside the building, although the cellar of the tannery next door was under water in 1994.
The council lets the building itself. The last tenant, a brewery, paid 7,250 crowns per month. The council now asks a rent of 8,450 crowns per month, water included, and offers a lease of 12 years. It wants an answer by the end of September, because a furniture maker has also asked for the building.
The draft of the lease has 31 clauses. Most of them are usual. The council may visit the building twice a year after a notice of 14 days. The tenant pays for the lamps, the locks and the cleaning of the drains, and the council pays for the roof and the outer walls. If the tenant leaves early, the council keeps the racks. A lawyer of the cooperative has read the draft and asked for two small changes, which the council has accepted.
Electricity comes from the municipal utility. Households in Orvane pay 164 crowns per MWh. For the cold store the utility has confirmed a price of 131 crowns per MWh in writing, fixed for five years. It counted four short power cuts last year, none of them longer than 25 minutes.
A cold store needs a stronger grid connection than the dairy had. The utility will build it for a single payment of 41,700 crowns, which covers the cable, the transformer and the meter. The work takes 10 weeks from the order and cannot start while the ground is frozen.
The surveyor measured the rooms in May. With the present racks the building holds 2,650 tonnes of fruit at the right temperature. A mezzanine could add 300 tonnes, but nobody has asked for a permit or a price.
The cooperative's own driver made the trip from the farms' depot on six working days with a loaded truck. The mean travel time was 38 minutes. The slowest trip, behind a harvester, took 55 minutes. The quay can take two trucks at a time, and a third can wait at the tannery.
The farmers on the south bank have a longer way, because they must first bring their fruit to the depot. That is so for every town in this comparison, and the board has decided to leave it out. The valley road is cleared first when it snows. In the last winter it was closed on one day, after a tree had fallen. The old railway carries no goods today, and the rails beside the quay are used by a museum train on Sundays.
The neighbours are a boat yard and nine houses. The council allows deliveries from 5 in the morning until 22 at night. The employment office has 140 people on its books who have worked in a warehouse. The harbour master would like the cooperative to share the cost of new lamps on the quay, but has made no proposal yet.
The council sent three letters of support with the dossier. One is from the school, which would like to visit the store with its classes. One is from the baker, who hopes for customers in the morning. One is from the fishing club, which asks that the trucks drive slowly past the landing stage. None of the letters promises money. The council has also sent a film of 7 minutes about the town."""

KESTMOOR = """Dossier: Kestmoor
Kestmoor is a market town on the plateau, with 18,700 inhabitants and the only agricultural college of the region. The site is on the ring road, between a saw mill and a depot for road salt. It belongs to the Averin family, who ran a vegetable trade there until 2021.
There are two halls from 2004, joined by a covered passage. Together they have a floor of 1,750 square metres. The cooling plant was serviced every year, and the last report found one worn pump, which the owners have since replaced. The insulation of the smaller hall has a damp corner of about 6 square metres. The owners will repair it before the handover.
The yard is paved and drained. It has room for five trucks and a weighbridge that nobody has used since the vegetable trade ended. The weighbridge would need a new certificate. Beside the smaller hall stands an office with four rooms, a kitchen and a shower. The fence is 2.2 metres high, and the gate can be opened from the cab of a truck. Two cameras watch the yard, and the recordings are deleted after 72 hours.
The family opened the talks at 9,100 crowns per month. After two meetings it signed an offer of 7,900 crowns per month, with the office heating included. The lease would run for eight years, and either side could end it after the fifth. The deposit is returned with interest.
The owners would like to keep one garage on the site for an old tractor. They have shown the insurance papers, which are in order, and the plans of both halls. The cooperative may paint the halls in its own colours. It may not put up a higher building, because the saw mill has a right to light that is entered in the land register. The owners live next door and say that they are glad to help when something breaks.
The regional supplier has a list price of 149 crowns per MWh. Its signed offer for the cold store is 124 crowns per MWh for the first three years. After that the price follows an index that the dossier does not explain. The supplier would also rent out a generator, which the board has not asked for.
The connection to the grid needed two rounds. In its letter of 9 April the grid operator put the connection at 38,600 crowns. It withdrew that figure on 2 June, because its survey had missed a river crossing. The valid quotation for the connection is 64,300 crowns, to be paid once. The operator can finish the work in 16 weeks.
The racks that the owners leave behind hold 2,480 tonnes of fruit. The owners' inventory lists every rack by its number, and the cooperative's surveyor checked one rack in five without finding a mistake. More racks would not fit, because the fire brigade wants the passage kept clear.
Three test trips with a loaded truck, on different weekdays, took 51 minutes on average from the farms' depot. The last part of the road is being widened until the autumn of next year. The road office expects delays of a few minutes but no closure.
Buses stop at the ring road every 20 minutes during the day, which matters for the staff. A cycle path leads to the college. The winter on the plateau is hard, and the town keeps 850 tonnes of salt in the depot beside the site. The driver noted that the gate lies behind a bend and that a mirror would help. The town has promised to put one up, whoever rents the site.
The college would send 20 trainees a year for a month each. The saw mill works in two shifts, so noise at night would disturb nobody. The town council has no objection to the project, and it has said so in a letter, but it offers no money.
The dossier ends with a list of firms that work with cold stores in the region. There are 13 of them, and four have their workshop in the town itself. The cooperative spoke to two. Both said that the cooling plant is of a common type and that spare parts arrive within three days. One of them serviced the plant for the Averin family and still has its records."""

TILLBREK = """Dossier: Tillbrek
Tillbrek is a small place with 4,600 inhabitants at the upper end of the valley. The regional development agency recommends it warmly and wrote most of this dossier. According to the agency's route planner, the farms' depot is 49 minutes away by truck. The agency also points to the clean air, the low taxes and the view.
The store was built in 2015 for a fish wholesaler who gave up after three seasons. It is the newest of the buildings that the board has looked at. The doors are 3.6 metres wide, the floor is level, and the cooling plant has run for only 5,200 hours. A faint smell remained in the first hall, but a cleaning firm removed it in spring.
The building has a glass front towards the street, which the wholesaler wanted for a shop. The glass lets in heat on summer afternoons, and the agency has fitted blinds. Behind the building lies a meadow that the agency would lease as well, for a price that can be discussed. There are two ramps, one of them under a roof. The ramps were made for small vans, but the surveyor thinks that trucks can use them with a steel plate.
The agency owns the store and wants it used. Its offer is a rent of 6,720 crowns per month for a lease of 15 years. A farm shop in the same street pays 2,150 crowns per month for a much smaller building. The agency would let the cooperative put its name on the roof.
The agency asks the tenant to stay for at least five years. After that the tenant can leave with a notice of nine months. It also asks for a report each spring on the number of people employed, because it has to show that the building serves the valley. The agency has written to the board four times and has offered to send a bus for the members, so that everybody can see the place before the decision.
A small hydropower station 3 kilometres upstream supplies the town. The station sells to the cold store at 117 crowns per MWh, and the contract runs for ten years. The households of the town pay 138 crowns per MWh. In dry summers the station buys power from outside, at its own expense.
The agency's dossier praises the station at length. It was built in 1962, has two turbines and is looked after by a family in the third generation. Visitors can see the turbines on the first Saturday of the month. A second station is planned further up, but the plan has waited for a decision since 2017, and the dossier does not say what it would mean for the price.
Most of the cable is already there, because the fish wholesaler needed it. The grid operator will renew the rest for a single payment of 29,800 crowns. The work takes 4 weeks and can be done in any season.
The building holds 3,100 tonnes of fruit, according to the survey of June. That is more than the members harvested in any of the last seven years. The board could let one bay to somebody else, although the agency would have to agree.
In June the cooperative tested the road. On four working days a loaded truck from the farms' depot needed 67 minutes on average to reach the store, because trucks may not cross the old bridge and have to go round by the ford. The regional road office has no plan to strengthen the bridge.
The road over the ford is closed for a few hours when the snow melts. In a normal spring that happens on three or four days. The people of Tillbrek are used to it and keep a list of telephone numbers by which they warn each other. The agency writes that the ford is one of the most beautiful places of the valley and that many visitors stop there to take a picture.
The agency has offered to pay for an opening party and a new sign. Five people in the town have experience with cold stores, all of them from the fish trade. The nearest mechanic for cooling plants is in Kestmoor."""

SOURCES = {"rules": RULES, "orvane": ORVANE, "kestmoor": KESTMOOR, "tillbrek": TILLBREK}
TOWNS = ("Orvane", "Kestmoor", "Tillbrek")

# --- the answer key --------------------------------------------------------------

FACTS = {
    "Orvane": {"monthly_rent": 8450, "energy_price": 131, "connection_fee": 41700, "capacity": 2650, "road_minutes": 38},
    "Kestmoor": {"monthly_rent": 7900, "energy_price": 124, "connection_fee": 64300, "capacity": 2480, "road_minutes": 51},
    "Tillbrek": {"monthly_rent": 6720, "energy_price": 117, "connection_fee": 29800, "capacity": 3100, "road_minutes": 67},
}
ENERGY_MWH = 900
TOTALS = {town: 12 * f["monthly_rent"] + ENERGY_MWH * f["energy_price"] + f["connection_fee"] for town, f in FACTS.items()}
RANKING = ["Orvane", "Kestmoor"]          # Tillbrek is the cheapest, but the measured road time is over the limit
WITHDRAWN = ("Kestmoor", "connection_fee", 38600)   # with it, Kestmoor would look cheaper than Orvane
ESTIMATE = ("Tillbrek", "road_minutes", 49)         # with it, Tillbrek would be allowed and win
# members_in_favour is in none of the sources; 187 came and 212 may vote, which is something else

# --- the question ----------------------------------------------------------------

QUESTION = """Which town should Velloway Growers choose for its cold store? Use only the four sources below and follow the rules memo.

Give for each of the three towns the five facts that the decision needs, each with the id of its source and a quote that is copied from it word for word, and the first-year cost. Rank the towns that meet both limits, best first. Name every disagreement between passages of the sources that concerns one of these facts. Say how many members voted in favour. Where the sources do not state something, answer null: never guess. Check the answer against the sources before you give it."""

ANSWER_FORM = """End your reply with one JSON code block in the form below. Put it in the reply itself, not in a file or an artifact. Write numbers without units and without separators. The units are crowns per month for monthly_rent, crowns per MWh for energy_price, crowns for connection_fee and first_year_cost, tonnes for capacity, and minutes with a loaded truck from the farms' depot for road_minutes.

```json
{
  "towns": {
    "Orvane": {
      "monthly_rent": {"value": NUMBER or null, "source": "ID", "quote": "TEXT"},
      "energy_price": the same three fields,
      "connection_fee": the same three fields,
      "capacity": the same three fields,
      "road_minutes": the same three fields,
      "first_year_cost": NUMBER or null
    },
    "Kestmoor": the same fields,
    "Tillbrek": the same fields
  },
  "ranking": ["TOWN", ...],
  "disagreements": [{"town": "TOWN", "subject": "TEXT", "values": [NUMBER, ...]}, ...],
  "members_in_favour": NUMBER or null,
  "summary": "the recommendation and its reasons, at most 120 words"
}
```"""


def pack() -> str:
    """The sources as both runs get them."""
    return "\n\n".join(f'<source id="{name}">\n{text}\n</source>' for name, text in SOURCES.items())
