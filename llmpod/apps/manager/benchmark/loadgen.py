"""基准测试的负载构造：按目标 token 数生成确定性输入文本。

前缀连续与否是模式的**语义**而不是实现细节——它直接决定请求落在路由池的哪个端点
上。网关的会话亲和按「每条非垫场消息」各算一个边界哈希，查时从最长往回取首个命中。
固定并发与阶梯每个请求只有一条 user 消息：只要这条消息的内容互不相同，第一个边界
就永远不命中 → 请求按权重散布到全部端点，测的是路由池整体；同时保证「每请求输入
长度达标」与「前缀缓存未命中」的冷路径语义成立。

**负载是自然形态的英文**（常用词按自然语言里的长度分布混合），不是随机字母串。
原因：token 数没有 tokenizer 依赖，只能按「ASCII 约 4 字符 1 token」估算（与网关计费
预估同一口径）。这个口径对自然语言是准的；对随机字母串只有真实值的一半——常用英文
词在分词器里几乎都是「一个词一个 token」，而随机字母串要两三个字母才切一块。用随机
串生成「1 万 token」的负载，引擎实际收到的是近 2 万，上下文校验会放行实际超限的配置。
按平均词长约 3 个字母配比，实测字符/token 落在 4.1 左右，标称长度与实际基本一致。

**报告一律以响应 usage 的实测为准**，这里的目标值只是构造意图。同一 (seed, 序号)
永远生成同一段文本，负载可复现。
"""

from __future__ import annotations

import random

from llmpod.apps.proxyserver.pricing import _text_token_estimate

# 构造器版本：生成方式变了就递增，随 run 的配置快照落库，旧报告据此知道自己用的哪版
LOADGEN_VERSION = "g2"

# token 估算口径说明（写进配置快照与报告）
TOKEN_ESTIMATE_NOTE = "输入长度为估算值：无 tokenizer 依赖，负载用自然形态的常用英文词按 ASCII 约 4 字符 1 token 构造；实测以响应 usage 为准"

_CHARS_PER_TOKEN = 4

# 词表按字母数分档。每档的词都是真实的常用英文词（分词器里几乎都是整词一个 token）。
# 各档在生成时被取到的比例见 _LENGTH_WEIGHTS——它决定平均词长，也就决定了估算的准确度。
_VOCABULARY: dict[int, str] = {
    2: ("am an as at be by do go he if in is it me my no of on or so to up us we "),
    3: (
        "all and any are ask big bit can day end eye far "
        "few fix fly for fun get gun had her him his hit "
        "hot its job key law lay leg let lot low man map "
        "may mix net new nor not now off oil old our out "
        "own pay per pop put red rid row run say see set "
        "sir sit six tax ten the tie ton top try two use "
        "via war was way who why win yes yet you "
    ),
    4: (
        "able also area away baby back ball bank base been body book "
        "born both call came care case city club come cool cost data "
        "date dead deal desk door duty each east easy edge else even "
        "ever face fact fall farm fast fear feel feet fell felt file "
        "fill film find fine fire firm fish five flat flow food foot "
        "form four free from full fund game girl give goal goes gold "
        "gone good grow half hand hard have head hear heat held help "
        "here high home hour into just keep kind lady last left life "
        "like line live long look made main make more most move must "
        "name need next onto open over part past real room same seem "
        "show side such sure take tale talk tall tank tape team tell "
        "tend than that them they this time turn used very walk want "
        "week well were what when wide wife will wish with word work "
        "year your "
    ),
    5: (
        "about above after again along among begin being below black bread bring "
        "build cause chain chair check child china class clean clear climb close "
        "coast could count cover cross crowd dance dream drive earth eight enjoy "
        "enter equal event every exact exist extra faith field fight final first "
        "floor focus force forth forty frame fresh front fruit funny given glass "
        "grade grand grass green group guide happy heart heavy horse hotel house "
        "human image index issue joint judge known large laugh learn least leave "
        "legal level light limit local lucky lunch magic major maker match maybe "
        "mayor meant media metal might minor mixed model money month moral motor "
        "mount mouth movie music needs never night north noted novel nurse occur "
        "ocean offer often olive order other ought outer owned owner paint paper "
        "party pause peace phase phone photo piano piece pilot pitch place plain "
        "plane plant plate point pound power press price pride prime print prize "
        "proof proud prove queen quick quiet quite radio raise range rapid ratio "
        "reach ready refer right rival river rough round route royal rural scale "
        "scene scope score sense serve seven shall shape share sharp sheet shelf "
        "shift shirt shock shoot short shown sight since sixth skill sleep slide "
        "slope small smart smile smoke solar solid solve sorry sound south space "
        "spare speak speed spend spent split sport staff stage stair stand start "
        "state steam steel stick still stock stone stood stoop store storm story "
        "strip stuck study stuff style sugar suite sunny super sweet swept swing "
        "table taken tasks taste teach teeth tenth terms tests thank their theme "
        "there these thick thing think third those three threw throw tight times "
        "tired title today token torch total touch tough tower towns trade trail "
        "train treat trend trial tribe trick tried tries truck truly trust truth "
        "twice under union unite unity until upper urban usage usual vague valid "
        "value video virus visit vital voice voted vowel wagon waste watch water "
        "wheel where which while white whole whose woman women world worry worse "
        "worth would wound write wrong wrote years yield young youth "
    ),
    6: (
        "August Soviet amount animal annual answer appeal appear arrive artist assist assume "
        "attack basket battle beauty become before belong better beyond border bottle bottom "
        "bridge bright broken budget burden button camera canvas carbon career castle chance "
        "change choice choose chosen church circle clever client coffee column common copper "
        "corner cotton couple cousin create credit crisis critic custom damage danger debate "
        "decade decide defeat defend define degree demand depend deputy desert design desire "
        "detail detect device dinner direct doctor dollar domain donkey double driver during "
        "easily eating editor effect effort either eleven emerge empire employ enable ending "
        "energy engage engine enough ensure entire equity escape estate ethnic exceed except "
        "expand expect expert export extend extent fabric facing factor family father fellow "
        "female fields figure filing finger flying follow formal format foster fought fourth "
        "frozen future garden gather gender gentle glance global golden ground growth hammer "
        "handle happen hardly having health heaven height hidden hockey holder hollow honest "
        "horror hunger hungry impact import income indeed injury inside intake intent invest "
        "island itself jacket jungle keeper lastly latter launch lawyer leader league linked "
        "liquid listen little living locked longer lovely luxury mainly making mammal manage "
        "manner marble margin marine marked market master matter mature meadow medium member "
        "memory mental merely middle mighty minute mirror mobile modern modest module moment "
        "monkey mosaic mostly mother motion moving murder muscle museum mutual myself narrow "
        "nation native nature nearby nearly needle nephew nicely nobody normal notice notion "
        "number object obtain occupy offend office option orange origin outfit output oxygen "
        "palace pardon parent partly patent patrol peanut pencil people pepper period permit "
        "person phrase planet player please plenty pocket poetry police policy polish porter "
        "pretty priest prince prison profit prompt proper proton public puzzle rabbit random "
        "rarely rather rating reader really reason recall recent record reduce reform refuse "
        "regard regime region relate relief remain remark remedy remove rental repair repeat "
        "report rescue resort result retail retain retire return reveal review reward rhythm "
        "ribbon riding rising ritual robust rocket rubber rugged saddle safety sailor salary "
        "sample saving scheme school scream screen script season second secret sector secure "
        "seeing seldom select seller senior series settle severe shadow shaped shared shield "
        "should shower shrimp signal silent silver simple simply singer single sister smooth "
        "soccer social solely sorted source sphere spirit spread spring square stable statue "
        "status steady stereo street strict strike string stripe stroke strong struck studio "
        "stupid submit subtle sudden suffer summer sunset supply surely survey switch symbol "
        "system tackle talent target temple tenant tender tennis theory thirty though thread "
        "threat thrown ticket timber tissue toffee travel trying tunnel turtle twelve unable "
        "unfair unique united unless unlike update upward urgent useful valley valued vendor "
        "verbal versus vessel victim virtue vision visual volume voters walnut wanted wealth "
        "weapon weekly weight window winner winter wisdom within wizard wonder wooden worker "
        "yellow "
    ),
    7: (
        "attempt average balance because bedroom believe beneath benefit besides between billion brother "
        "brought caption careful carrier caution ceiling century certain chamber channel chapter charity "
        "chicken citizen clarity classic climate closest college combine comfort command comment company "
        "compare compete complex concept concern concert conduct confirm connect consist contact contain "
        "content contest context control convert cooking correct council counsel counter country courage "
        "crystal culture curious current cushion cutting deliver density deposit despite destroy develop "
        "diamond digital dispute distant divorce drawing driving dynamic eastern economy edition elderly "
        "element engaged enhance evening exactly examine example exhibit expense explain explore express "
        "extreme factory faculty failure fashion feature federal feeling fiction fifteen finance finding "
        "fishing fitness flavour foreign forever forming formula fortune forward freight funeral further "
        "gallery general genuine gesture getting gravity greater greatly habitat hallway harbour harmony "
        "heading healthy hearing heavily helpful herself highway history holiday horizon hostile housing "
        "however hundred hunting husband illegal illness imagine improve include initial inquiry insight "
        "install instead involve journal journey justice kitchen knowing landing largely lasting laundry "
        "lawsuit leather lecture lengthy liberal liberty library license limited listing longest looking "
        "machine manager mandate margins married massive maximum meaning measure medical meeting mention "
        "message million mineral minimum missing mission mistake mixture monitor monthly morning musical "
        "mystery natural neither nervous network nothing nowhere obvious offense officer ongoing opening "
        "operate opinion optical organic outcome outline outside overall package parking partner passage "
        "passion patient pattern payment penalty pension percent perfect perform perhaps physics picture "
        "pioneer plastic pleased plumber popular portion poverty precise predict premier premium prepare "
        "present prevent primary printer privacy private problem proceed process produce product profile "
        "program project promise promote protect protein protest provide publish purpose pursuit pushing "
        "quality quarter radical railway readily reality realize receipt regular related release remains "
        "removal renewal replace request require reserve resolve respect respond restore retired revenue "
        "reverse rolling roughly routine running satisfy science scratch section segment serious service "
        "setting seventh several shelter shortly showing silence similar sitting sixteen skilled smaller "
        "society solving somehow someone speaker special species specify sponsor stadium staring station "
        "sticker storage strange stretch student subject succeed suggest summary support suppose supreme "
        "surface surgeon surgery surplus suspect sustain teacher tension theater thought through tonight "
        "totally touched tourism towards tracked traffic tragedy trailer trained transit trouble typical "
        "uniform unknown unusual upgrade utility variety vehicle venture version veteran viewing village "
        "vintage violent virtual visible visitor vitamin waiting walking wanting warning weather webcast "
        "website wedding weekend welcome welfare western whereas whether willing winning without witness "
        "working worried writing written "
    ),
}

# 各档被取到的相对比例（与 _VOCABULARY 的键一一对应，每档都必须有权重）。平均词长由此
# 决定在 3 个字母左右，实测字符/token ≈ 4，与估算口径基本一致。改动这里要重新量过并递增版本号。
_LENGTH_WEIGHTS: dict[int, int] = {2: 40, 3: 28, 4: 14, 5: 9, 6: 5, 7: 4}


def _check_vocabulary() -> None:
    """启动期自检：词表与权重表必须严格对应，每个词的长度必须与所在档一致。

    词表是手写字面量，最容易出的错是「忘了按空格拆」或「加了档忘配权重」——那会让
    生成的负载完全不是预期的样子，而且不会报错，只会让长度悄悄失准。所以在这里拦。
    """
    problems: list[str] = []
    if set(_VOCABULARY) != set(_LENGTH_WEIGHTS):
        problems.append(f"词表档位 {sorted(_VOCABULARY)} 与权重档位 {sorted(_LENGTH_WEIGHTS)} 不一致")
    for n, words in _VOCABULARY.items():
        split = words.split()
        if not split:
            problems.append(f"{n} 字母档是空的")
        wrong = [w for w in split if len(w) != n or not w.isalpha() or not w.isascii()]
        if wrong:
            problems.append(f"{n} 字母档里有长度或字符不符的词: {wrong[:5]}")
        if len(set(split)) != len(split):
            problems.append(f"{n} 字母档内有重复词")
    if problems:
        raise RuntimeError("负载构造词表有误: " + "；".join(problems))


_check_vocabulary()


def estimate_text_tokens(text: str) -> int:
    """文本的估算 token 数（与网关计费预估同一口径）。"""
    return _text_token_estimate(text)


class LoadGenerator:
    """确定性负载生成器。同一种子下，同序号的请求永远得到同一段输入。"""

    def __init__(self, *, seed: int, input_tokens: int) -> None:
        self.seed = seed
        self.input_tokens = input_tokens
        self._pick = _build_picker(seed)

    def messages(self, index: int) -> list[dict]:
        """第 ``index`` 个请求的 messages：单条 user 消息，内容各请求互不相同。

        文本全是 ASCII（英文单词与数字），所以估算 token 数恰好等于目标值。
        """
        return [{"role": "user", "content": self.prompt(index)}]

    def prompt(self, index: int) -> str:
        """第 ``index`` 个请求的输入文本。

        开头是一句带序号的表头（保证任意两个请求的文本从第一句起就不同），其后用词表
        填充到目标长度，末尾裁到恰好等于目标。填充部分是英文词，按「4 字符 1 token」
        估算是准的。表头含序号数字，数字的分词效率低，所以短负载的真实 token 会略高于
        标称——这点由创建时的聊天模板余量兜住。

        随机种子不写进表头：它有 10 位，在短负载里会显著拉高真实 token 数；种子已随
        run 的配置快照落库，报告可查，不需要每个请求都带。
        """
        rng = _rng(self.seed, "prompt", index)
        header = f"{index} request of the benchmark run."
        return _fill_to_length(header, self.input_tokens, rng, self._pick)

    def token_estimate(self) -> int:
        """全部请求共同的估算 token 数（表头在各序号间只差几位数字，差别在 1 token 内）。"""
        return estimate_text_tokens(self.prompt(0))

    # -- Coding Agent 会话用的构造 -------------------------------------------------
    def turn_input(self, session_index: int, turn_index: int) -> str:
        """一轮的 user 输入：各会话各轮互不相同（内容派生的请求区分度）。"""
        rng = _rng(self.seed, "turn", session_index, turn_index)
        head = f"Session {session_index} turn {turn_index}: review the project and answer."
        return _fill_to_length(head, self.input_tokens, rng, self._pick)

    def session_noise(self, session_index: int, length_tokens: int) -> str:
        """会话专属的等长填充（``vary`` 前缀策略用），放在每条 user 输入的最前面。

        等长靠「取到恰好 length_tokens」保证：各会话的噪声 token 数相同、内容不同，
        所以前缀各不相同但长度可比——不会因为某个会话的输入更长而改变负载。
        """
        rng = _rng(self.seed, "session-noise", session_index)
        head = f"Ref {session_index}."
        return _fill_to_length(head, length_tokens, rng, self._pick)

    def tool_result(self, session_index: int, turn_index: int, call_index: int, result_tokens: int) -> str:
        """工具返回的确定性内容（模拟一段文件检索片段），无副作用、不执行任何代码。

        结果体积决定下一次调用的输入增长，所以按 ``result_tokens`` 生成，同一位置永远
        是同一段内容。
        """
        rng = _rng(self.seed, "tool-result", session_index, turn_index, call_index)
        head = f"[search result: session {session_index} turn {turn_index} call {call_index}]"
        return _fill_to_length(head, result_tokens, rng, self._pick)


def _fill_to_length(head: str, target_tokens: int, rng: random.Random, pick) -> str:
    """以 ``head`` 开头、用词表填充到估算恰好 ``target_tokens`` 个 token。

    按字符数做预算（英文词 4 字符约 1 token），最后裁到恰好等于目标——末尾一个词可能
    被截去尾部，对负载没有影响，长度达标才有。目标比 ``head`` 还短时裁 ``head``。
    """
    total_chars = _CHARS_PER_TOKEN * target_tokens
    if len(head) >= total_chars:
        return head[:total_chars]
    parts: list[str] = []
    length = len(head)
    while length < total_chars:
        word = pick(rng)
        parts.append(word)
        length += len(word) + 1  # 词前有一个空格
    return head + " " + " ".join(parts)[: total_chars - len(head) - 1]


def _rng(seed: int, *stream: object) -> random.Random:
    """按种子与流名派生独立随机流：不同的键互不影响，同一个键永远得到同一个流。"""
    joined = "|".join(str(key) for key in stream)
    return random.Random(f"{LOADGEN_VERSION}:{seed}:{joined}")


def _build_picker(seed: int):
    """构造「从混合词表里取一个词」的函数。

    先按长度档位加权抽档、再在该档内均匀取词：每个词被取到的概率只取决于它所在的档，
    不会因为某档词多而被整体多取。
    """
    lengths = list(_VOCABULARY)
    # cumulative[i] = 抽中前 i 档的累计权重
    cumulative: list[int] = []
    running = 0
    for n in lengths:
        running += _LENGTH_WEIGHTS[n]
        cumulative.append(running)
    total = running
    # 各档的取词顺序由种子打乱：同一种子下词序固定，负载可复现
    order_rng = _rng(seed, "vocabulary-order")
    shuffled = {n: words.split() for n, words in _VOCABULARY.items()}
    for n in shuffled:
        order_rng.shuffle(shuffled[n])

    def pick(rng: random.Random) -> str:
        draw = rng.randrange(total)
        for i, bound in enumerate(cumulative):
            if draw < bound:
                bucket = shuffled[lengths[i]]
                return bucket[rng.randrange(len(bucket))]
        return shuffled[lengths[-1]][0]  # 不会到这里，兜底

    return pick


__all__ = [
    "LOADGEN_VERSION",
    "TOKEN_ESTIMATE_NOTE",
    "estimate_text_tokens",
    "LoadGenerator",
]
