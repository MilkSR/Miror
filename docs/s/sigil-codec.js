// Miror Sigil wire format. No catalog or network access is needed to encode or decode a collection.
(function () {
  'use strict';

  // Frozen practical-v1 symbols in SigilAlphabetRegistry.kt order.
  const PRACTICAL_V1_SYMBOLS =
    "ͰͱͲͳͶͷͺͻͼͽͿΆΈΉΊΌΎΏΐΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩΪΫάέήίΰαβγδεζηθικλμνξοπρςστυφχψωϊϋόύώ" +
    "ϏϐϑϒϓϔϕϖϗϘϙϚϛϜϝϞϟϠϡϢϣϤϥϦϧϨϩϪϫϬϭϮϯϰϱϲϳϴϵϷϸϹϺϻϼϽϾϿЀЁЂЃЄЅІЇЈЉЊЋЌЍЎЏАБВГДЕЖЗИЙКЛМНОП" +
    "РСТУФХЦЧШЩЪЫЬЭЮЯабвгдежзийклмнопрстуфхцчшщъыьэюяѐёђѓєѕіїјљњћќѝўџѠѡѢѣѤѥѦѧѨѩѪѫѬѭѮѯ" +
    "ѰѱѲѳѴѵѶѷѸѹѺѻѼѽѾѿҀҁҊҋҌҍҎҏҐґҒғҔҕҖҗҘҙҚқҜҝҞҟҠҡҢңҤҥҦҧҨҩҪҫҬҭҮүҰұҲҳҴҵҶҷҸҹҺһҼҽҾҿӀӁӂӃӄӅӆӇ" +
    "ӈӉӊӋӌӍӎӏӐӑӒӓӔӕӖӗӘәӚӛӜӝӞӟӠӡӢӣӤӥӦӧӨөӪӫӬӭӮӯӰӱӲӳӴӵӶӷӸӹӺӻӼӽӾӿԀԁԂԃԄԅԆԇԈԉԊԋԌԍԎԏԐԑԒԓԔԕԖԗ" +
    "ԘԙԚԛԜԝԞԟԠԡԢԣԤԥԦԧԨԩԪԫԬԭԮԯԱԲԳԴԵԶԷԸԹԺԻԼԽԾԿՀՁՂՃՄՅՆՇՈՉՊՋՌՍՎՏՐՑՒՓՔՕՖՙաբգդեզէըթժիլխծկհձ" +
    "ղճմյնշոչպջռսվտրցւփքօֆևႠႡႢႣႤႥႦႧႨႩႪႫႬႭႮႯႰႱႲႳႴႵႶႷႸႹႺႻႼႽႾႿჀჁჂჃჄჅჇჍაბგდევზთიკლმნოპჟრს" +
    "ტუფქღყშჩცძწჭხჯჰჱჲჳჴჵჶჷჸჹჺჼჽჾჿሀሁሂሃሄህሆሇለሉሊላሌልሎሏሐሑሒሓሔሕሖሗመሙሚማሜምሞሟሠሡሢሣሤሥሦሧረሩሪራሬርሮሯሰሱሲ" +
    "ሳሴስሶሷሸሹሺሻሼሽሾሿቀቁቂቃቄቅቆቇቈቊቋቌቍቐቑቒቓቔቕቖቘቚቛቜቝበቡቢባቤብቦቧቨቩቪቫቬቭቮቯተቱቲታቴትቶቷቸቹቺቻቼችቾቿኀኁኂኃኄኅኆኇኈኊ" +
    "ኋኌኍነኑኒናኔንኖኗኘኙኚኛኜኝኞኟአኡኢኣኤእኦኧከኩኪካኬክኮኯኰኲኳኴኵኸኹኺኻኼኽኾዀዂዃዄዅወዉዊዋዌውዎዏዐዑዒዓዔዕዖዘዙዚዛዜዝዞዟዠዡዢዣዤ" +
    "ዥዦዧየዩዪያዬይዮዯደዱዲዳዴድዶዷዸዹዺዻዼዽዾዿጀጁጂጃጄጅጆጇገጉጊጋጌግጎጏጐጒጓጔጕጘጙጚጛጜጝጞጟጠጡጢጣጤጥጦጧጨጩጪጫጬጭጮጯጰጱጲጳጴጵጶጷ" +
    "ጸጹጺጻጼጽጾጿፀፁፂፃፄፅፆፇፈፉፊፋፌፍፎፏፐፑፒፓፔፕፖፗፘፙፚᎠᎡᎢᎣᎤᎥᎦᎧᎨᎩᎪᎫᎬᎭᎮᎯᎰᎱᎲᎳᎴᎵᎶᎷᎸᎹᎺᎻᎼᎽᎾᎿᏀᏁᏂᏃᏄᏅᏆᏇᏈᏉᏊᏋᏌ" +
    "ᏍᏎᏏᏐᏑᏒᏓᏔᏕᏖᏗᏘᏙᏚᏛᏜᏝᏞᏟᏠᏡᏢᏣᏤᏥᏦᏧᏨᏩᏪᏫᏬᏭᏮᏯᏰᏱᏲᏳᏴᏵᏸᏹᏺᏻᏼᏽᐁᐂᐃᐄᐅᐆᐇᐈᐉᐊᐋᐌᐍᐎᐏᐐᐑᐒᐓᐔᐕᐖᐗᐘᐙᐚᐛᐜᐝᐞᐟᐠᐡ" +
    "ᐢᐣᐤᐥᐦᐧᐨᐩᐪᐫᐬᐭᐮᐯᐰᐱᐲᐳᐴᐵᐶᐷᐸᐹᐺᐻᐼᐽᐾᐿᑀᑁᑂᑃᑄᑅᑆᑇᑈᑉᑊᑋᑌᑍᑎᑏᑐᑑᑒᑓᑔᑕᑖᑗᑘᑙᑚᑛᑜᑝᑞᑟᑠᑡᑢᑣᑤᑥᑦᑧᑨᑩᑪᑫᑬᑭᑮᑯᑰᑱ" +
    "ᑲᑳᑴᑵᑶᑷᑸᑹᑺᑻᑼᑽᑾᑿᒀᒁᒂᒃᒄᒅᒆᒇᒈᒉᒊᒋᒌᒍᒎᒏᒐᒑᒒᒓᒔᒕᒖᒗᒘᒙᒚᒛᒜᒝᒞᒟᒠᒡᒢᒣᒤᒥᒦᒧᒨᒩᒪᒫᒬᒭᒮᒯᒰᒱᒲᒳᒴᒵᒶᒷᒸᒹᒺᒻᒼᒽᒾᒿᓀᓁ" +
    "ᓂᓃᓄᓅᓆᓇᓈᓉᓊᓋᓌᓍᓎᓏᓐᓑᓒᓓᓔᓕᓖᓗᓘᓙᓚᓛᓜᓝᓞᓟᓠᓡᓢᓣᓤᓥᓦᓧᓨᓩᓪᓫᓬᓭᓮᓯᓰᓱᓲᓳᓴᓵᓶᓷᓸᓹᓺᓻᓼᓽᓾᓿᔀᔁᔂᔃᔄᔅᔆᔇᔈᔉᔊᔋᔌᔍᔎᔏᔐᔑ" +
    "ᔒᔓᔔᔕᔖᔗᔘᔙᔚᔛᔜᔝᔞᔟᔠᔡᔢᔣᔤᔥᔦᔧᔨᔩᔪᔫᔬᔭᔮᔯᔰᔱᔲᔳᔴᔵᔶᔷᔸᔹᔺᔻᔼᔽᔾᔿᕀᕁᕂᕃᕄᕅᕆᕇᕈᕉᕊᕋᕌᕍᕎᕏᕐᕑᕒᕓᕔᕕᕖᕗᕘᕙᕚᕛᕜᕝᕞᕟᕠᕡ" +
    "ᕢᕣᕤᕥᕦᕧᕨᕩᕪᕫᕬᕭᕮᕯᕰᕱᕲᕳᕴᕵᕶᕷᕸᕹᕺᕻᕼᕽᕾᕿᖀᖁᖂᖃᖄᖅᖆᖇᖈᖉᖊᖋᖌᖍᖎᖏᖐᖑᖒᖓᖔᖕᖖᖗᖘᖙᖚᖛᖜᖝᖞᖟᖠᖡᖢᖣᖤᖥᖦᖧᖨᖩᖪᖫᖬᖭᖮᖯᖰᖱ" +
    "ᖲᖳᖴᖵᖶᖷᖸᖹᖺᖻᖼᖽᖾᖿᗀᗁᗂᗃᗄᗅᗆᗇᗈᗉᗊᗋᗌᗍᗎᗏᗐᗑᗒᗓᗔᗕᗖᗗᗘᗙᗚᗛᗜᗝᗞᗟᗠᗡᗢᗣᗤᗥᗦᗧᗨᗩᗪᗫᗬᗭᗮᗯᗰᗱᗲᗳᗴᗵᗶᗷᗸᗹᗺᗻᗼᗽᗾᗿᘀᘁ" +
    "ᘂᘃᘄᘅᘆᘇᘈᘉᘊᘋᘌᘍᘎᘏᘐᘑᘒᘓᘔᘕᘖᘗᘘᘙᘚᘛᘜᘝᘞᘟᘠᘡᘢᘣᘤᘥᘦᘧᘨᘩᘪᘫᘬᘭᘮᘯᘰᘱᘲᘳᘴᘵᘶᘷᘸᘹᘺᘻᘼᘽᘾᘿᙀᙁᙂᙃᙄᙅᙆᙇᙈᙉᙊᙋᙌᙍᙎᙏᙐᙑ" +
    "ᙒᙓᙔᙕᙖᙗᙘᙙᙚᙛᙜᙝᙞᙟᙠᙡᙢᙣᙤᙥᙦᙧᙨᙩᙪᙫᙬᙯᙰᙱᙲᙳᙴᙵᙶᙷᙸᙹᙺᙻᙼᙽᙾᙿᚠᚡᚢᚣᚤᚥᚦᚧᚨᚩᚪᚫᚬᚭᚮᚯᚰᚱᚲᚳᚴᚵᚶᚷᚸᚹᚺᚻᚼᚽᚾᚿᛀᛁᛂᛃ" +
    "ᛄᛅᛆᛇᛈᛉᛊᛋᛌᛍᛎᛏᛐᛑᛒᛓᛔᛕᛖᛗᛘᛙᛚᛛᛜᛝᛞᛟᛠᛡᛢᛣᛤᛥᛦᛧᛨᛩᛪᛮᛯᛰᛱᛲᛳᛴᛵᛶᛷᛸⰀⰁⰂⰃⰄⰅⰆⰇⰈⰉⰊⰋⰌⰍⰎⰏⰐⰑⰒⰓⰔⰕⰖⰗⰘⰙⰚⰛⰜⰝ" +
    "ⰞⰟⰠⰡⰢⰣⰤⰥⰦⰧⰨⰩⰪⰫⰬⰭⰮⰰⰱⰲⰳⰴⰵⰶⰷⰸⰹⰺⰻⰼⰽⰾⰿⱀⱁⱂⱃⱄⱅⱆⱇⱈⱉⱊⱋⱌⱍⱎⱏⱐⱑⱒⱓⱔⱕⱖⱗⱘⱙⱚⱛⱜⱝⱞⲀⲁⲂⲃⲄⲅⲆⲇⲈⲉⲊⲋⲌⲍⲎⲏ" +
    "ⲐⲑⲒⲓⲔⲕⲖⲗⲘⲙⲚⲛⲜⲝⲞⲟⲠⲡⲢⲣⲤⲥⲦⲧⲨⲩⲪⲫⲬⲭⲮⲯⲰⲱⲲⲳⲴⲵⲶⲷⲸⲹⲺⲻⲼⲽⲾⲿⳀⳁⳂⳃⳄⳅⳆⳇⳈⳉⳊⳋⳌⳍⳎⳏⳐⳑⳒⳓⳔⳕⳖⳗⳘⳙⳚⳛⳜⳝⳞⳟ" +
    "ⳠⳡⳢⳣⳤⳫⳬⳭⳮⳲⳳⴀⴁⴂⴃⴄⴅⴆⴇⴈⴉⴊⴋⴌⴍⴎⴏⴐⴑⴒⴓⴔⴕⴖⴗⴘⴙⴚⴛⴜⴝⴞⴟⴠⴡⴢⴣⴤⴥⴧⴭⴰⴱⴲⴳⴴⴵⴶⴷⴸⴹⴺⴻⴼⴽⴾⴿⵀⵁⵂⵃⵄⵅⵆⵇⵈⵉⵊⵋⵌ" +
    "ⵍⵎⵏⵐⵑⵒⵓⵔⵕⵖⵗⵘⵙⵚⵛⵜⵝⵞⵟⵠⵡⵢⵣⵤⵥⵦⵧⵯ";

  const MAX_SIGIL_CHARS = 32_768;
  const MAX_COMPAT_CHARS = 65_536;
  const MAX_ENVELOPE_BYTES = 4 * 1024 * 1024;
  const MAX_CORE_BYTES = 2 * 1024 * 1024;
  const MAX_EXTENSIONS = 256;
  const MAX_EXTENSION_BYTES = 1024 * 1024;
  const MAX_TOTAL_EXTENSION_BYTES = 4 * 1024 * 1024;
  const MAX_SOURCE_ROWS = 1_000_000;
  const MAX_PHYSICAL_ROWS = 131_072;
  const MAX_IDENTITIES = MAX_PHYSICAL_ROWS;
  const MAX_SUBSET_ITEMS = MAX_PHYSICAL_ROWS;
  const MAX_SETS = 4_096;
  const MAX_PREFIXES = 4_096;
  const MAX_RUNS_PER_SET = 4_096;
  const MAX_SET_ID_CHARS = 65_536;
  const MAX_PREFIX_CHARS = 65_536;
  const MAX_NUMERIC_DIGITS = 10;
  const MAX_ID_BYTES = 65_536;
  const MAX_TOTAL_IDENTITY_CHARS = 4_000_000;
  const MAX_VALUE_BYTES = 65_536;
  const MAX_TAGS_PER_ROW = 1_024;
  const MAX_TOTAL_TAGS = 100_000;
  const MAX_INT = 0x7fffffff;

  function check(valid, message) {
    if (!valid) throw new Error(message);
  }

  const BASE62 = '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz';
  const digitIndex = new Map(Array.from(PRACTICAL_V1_SYMBOLS, (s, i) => [s, i]));
  const asciiIndex = new Map(Array.from(BASE62, (s, i) => [s, i]));
  const hexByte = Array.from({ length: 256 }, (_, n) => n.toString(16).padStart(2, '0'));

  // Four base-2028 or eight base-62 digits fit exactly in a Number. Preserve
  // one zero digit per leading zero byte, then convert the big-endian integer.
  function createBaseNCodec(symbols, width, index) {
    const radix = symbols.length;
    const groupRadix = BigInt(radix) ** BigInt(width);
    return {
      encode(bytes) {
        let zeros = 0;
        while (bytes[zeros] === 0) zeros++;
        const start = symbols[0].repeat(zeros);
        if (zeros === bytes.length) return start;
        const value = BigInt('0x' + Array.from(bytes.subarray(zeros), byte => hexByte[byte]).join(''));
        // Split at powers of two groups so a large compatible code needs only
        // logarithmically many passes over its digits during conversion.
        const levels = [groupRadix];
        while (levels[levels.length - 1] <= value) {
          levels.push(levels[levels.length - 1] ** 2n);
        }
        const digits = [];
        function emit(block, level, padded) {
          if (level < 0) {
            let group = Number(block);
            let part = '';
            for (let i = 0; i < width && (padded || group); i++) {
              part = symbols[group % radix] + part;
              group = Math.floor(group / radix);
            }
            digits.push(part);
            return;
          }
          const divisor = levels[level];
          const high = block / divisor;
          if (high || padded) emit(high, level - 1, padded);
          emit(block % divisor, level - 1, padded || high > 0n);
        }
        emit(value, levels.length - 2, false);
        return start + digits.join('');
      },

      decode(body) {
        let zeros = 0;
        while (body[zeros] === symbols[0]) zeros++;
        if (zeros === body.length) return new Uint8Array(zeros);
        let value = 0n;
        let group = 0;
        for (let i = zeros; i < body.length; i++) {
          const digit = index.get(body[i]);
          check(digit !== undefined, 'Unknown share symbol at offset ' + i);
          group = group * radix + digit;
          if ((body.length - i - 1) % width === 0) {
            value = value * groupRadix + BigInt(group);
            group = 0;
          }
        }
        let hex = value.toString(16);
        if (hex.length % 2) hex = '0' + hex;
        const bytes = new Uint8Array(zeros + hex.length / 2);
        for (let i = 0; i < hex.length; i += 2) {
          bytes[zeros + i / 2] = parseInt(hex.slice(i, i + 2), 16);
        }
        return bytes;
      }
    };
  }

  const BaseNCodec = createBaseNCodec(PRACTICAL_V1_SYMBOLS, 4, digitIndex);
  // A fixed 32-byte block bounds every BigInt operation to at most 257 bits.
  const INCOMPLETE = 'Incomplete share link or code. Copy the full link or code again.';
  const CORRUPT = 'Corrupted share link or code (checksum mismatch). Ask for a fresh copy.';
  const widths = [0,2,3,5,6,7,9,10,11,13,14,15,17,18,19,21,22,
    23,25,26,27,29,30,31,33,34,35,37,38,39,41,42,43];
  // 62^5 * 2^16 < 2^46. All intermediate products fit exactly in Number.
  // The independent 32-byte blocks retain leading zeroes and bound work.
  const GROUP_BASE = 916132832;
  const Base62Codec = {
    encode(bytes) {
      const output = [], words = new Uint16Array(16);
      for (let start = 0; start < bytes.length; start += 32) {
        const size = Math.min(32, bytes.length - start), count = (size + 1) >>> 1;
        words.fill(0);
        for (let i = 0; i < size; i++) {
          const j = (size - i - 1) >>> 1;
          words[j] = words[j] * 256 + bytes[start + i];
        }
        let digits = '';
        while (digits.length < widths[size]) {
          let carry = 0;
          for (let i = count - 1; i >= 0; i--) {
            const n = carry * 65536 + words[i];
            words[i] = Math.floor(n / GROUP_BASE);
            carry = n - words[i] * GROUP_BASE;
          }
          for (let j = 0; j < 5 && digits.length < widths[size]; j++) {
            digits = BASE62[carry % 62] + digits;
            carry = Math.floor(carry / 62);
          }
        }
        output.push(digits);
      }
      return output.join('');
    },
    decode(body) {
      const tail = widths.indexOf(body.length % 43);
      check(tail >= 0, INCOMPLETE);
      const bytes = new Uint8Array(Math.floor(body.length / 43) * 32 + tail);
      const words = new Uint16Array(16);
      let pos = 0;
      for (let start = 0; start < bytes.length; start += 32) {
        const size = Math.min(32, bytes.length - start), count = (size + 1) >>> 1;
        const limit = pos + widths[size];
        words.fill(0);
        for (let end = pos + (widths[size] - 1) % 5 + 1; end <= limit; end += 5) {
          let carry = 0;
          while (pos < end) {
            const digit = asciiIndex.get(body[pos++]);
            check(digit !== undefined, 'Invalid Base62 digit');
            carry = carry * 62 + digit;
          }
          for (let i = 0; i < count; i++) {
            const n = words[i] * GROUP_BASE + carry;
            words[i] = n;
            carry = Math.floor(n / 65536);
          }
          check(!carry, 'Corrupted share link (invalid Base62 block)');
        }
        check(!(size & 1) || words[count - 1] < 256, 'Corrupted share link (invalid Base62 block)');
        for (let i = 0; i < size; i++) bytes[start + size - 1 - i] = words[i >>> 1] >>> (8 * (i & 1));
      }
      return bytes;
    }
  };

  function crc32(bytes) {
    let crc = -1;
    for (const byte of bytes) {
      crc ^= byte;
      for (let bit = 0; bit < 8; bit++) crc = (crc >>> 1) ^ (-(crc & 1) & 0xedb88320);
    }
    return ~crc >>> 0;
  }

  function verifyChecksum(payload) {
    check(payload.length >= 4, INCOMPLETE);
    const bytes = payload.subarray(0, -4);
    const view = new DataView(payload.buffer, payload.byteOffset, payload.byteLength);
    check(crc32(bytes) === view.getUint32(bytes.length, true), CORRUPT);
    return bytes;
  }

  function withChecksum(bytes) {
    const payload = new Uint8Array(bytes.length + 4);
    payload.set(bytes);
    new DataView(payload.buffer).setUint32(bytes.length, crc32(bytes), true);
    return payload;
  }

  // Exactly one version character forever: 1..9 then A..Z. CRC adds a four-byte tail.
  const MAX_PAYLOAD_BYTES = 2 * 1024 * 1024;
  const MAX_ASCII_CHARS = 1 + MAX_PAYLOAD_BYTES / 32 * 43 + 6;
  const AsciiCodeCodec = {
    encode(bytes) {
      check(bytes.length <= MAX_PAYLOAD_BYTES, 'Share link is too long');
      return '1' + Base62Codec.encode(withChecksum(bytes));
    },

    decode(code) {
      check(code.length <= MAX_ASCII_CHARS, 'Share link is too long');
      check(code.startsWith('1') && /^[0-9A-Za-z]+$/.test(code), 'Invalid share link');
      const payload = Base62Codec.decode(code.slice(1));
      check(payload.length <= MAX_PAYLOAD_BYTES + 4, 'Share link is too long');
      return verifyChecksum(payload);
    }
  };

  const SigilCodeCodec = {
    encode(bytes) {
      check(bytes.length <= MAX_COMPAT_CHARS, 'Sigil Code is too long');
      const code = 'Miror:' + BaseNCodec.encode(withChecksum(bytes));
      check(code.length <= MAX_SIGIL_CHARS, 'Sigil Code is too long');
      return code;
    },

    decode(code) {
      check(code.length <= MAX_SIGIL_CHARS, 'Sigil Code is too long');
      const text = code.normalize('NFC').trim();
      const prefix = /^(?:Miror:|M:|MIROR-SIGIL:([^:]+):([+-]?\d+):)/.exec(text);
      check(prefix, 'Not a Miror Sigil Code');
      if (prefix[1]) {
        check(prefix[1] === 'practical-v1' && Number(prefix[2]) === 1, 'Unsupported Sigil alphabet');
      }
      return verifyChecksum(BaseNCodec.decode(text.slice(prefix[0].length)));
    }
  };

  const COMPAT_PREFIX = 'MIROR-COMPAT-1:';
  const BASE64URL = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_';
  const SafeCodeCodec = {
    encode(bytes) {
      const length = COMPAT_PREFIX.length + Math.ceil((bytes.length + 4) * 4 / 3);
      check(length <= MAX_COMPAT_CHARS, 'Compatible Code is too long');
      let code = COMPAT_PREFIX;
      let buffer = 0;
      let bits = 0;
      for (const byte of withChecksum(bytes)) {
        buffer = (buffer << 8) | byte;
        bits += 8;
        while (bits >= 6) {
          bits -= 6;
          code += BASE64URL[(buffer >>> bits) & 63];
        }
      }
      if (bits) code += BASE64URL[(buffer << (6 - bits)) & 63];
      return code;
    },

    decode(code) {
      check(code.length <= MAX_COMPAT_CHARS, 'Compatible Code is too long');
      const text = code.trim();
      check(text.startsWith(COMPAT_PREFIX), 'Not a Miror Compatible Code');
      const body = text.slice(COMPAT_PREFIX.length);
      check(!body.includes('='), 'Compatible Code must not contain padding');
      check(body.length % 4 !== 1, 'Invalid Base64URL length');
      const payload = new Uint8Array(Math.floor(body.length * 3 / 4));
      let buffer = 0;
      let bits = 0;
      let offset = 0;
      for (const char of body) {
        const digit = BASE64URL.indexOf(char);
        check(digit >= 0, 'Unknown Compatible Code character');
        buffer = (buffer << 6) | digit;
        bits += 6;
        if (bits >= 8) {
          bits -= 8;
          payload[offset++] = buffer >>> bits;
        }
      }
      return verifyChecksum(payload);
    }
  };

  // ShareCodeLinks.kt matches the boundary before decoding any URL escapes.
  // Only the scheme and host are case-insensitive.
  const prefixes = ['Miror:', 'M:', 'MIROR-SIGIL:', COMPAT_PREFIX, '1'];
  const authority = /^(https?:\/\/(?:www\.)?miror\.dog|miror:\/\/(?:s|sigil))(?=[/?#]|$)/i;
  const rawStart = /(?:^|[(:<\[{"'“‘\x60])(?=(?:Miror|M|MIROR-SIGIL|MIROR-COMPAT-1)(?::|%3[Aa]))/;
  const whitespace = /[\p{Z}\t-\r\u001c-\u001f]/u;
  const percentDecoder = new TextDecoder('utf-8', { ignoreBOM: true });

  // Strip formatting only on the clipboard/URI surface. Shared UTF-8
  // strings, including intentional joiners and soft hyphens, are data.
  const stripFormats = text => text.replace(/[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]/g, '');

  function decodePercentRuns(input) {
    // Decode each contiguous byte sequence once, leaving + and malformed escapes intact.
    return input.replace(/(?:%[0-9a-f]{2})+/gi, run => {
      const bytes = new Uint8Array(run.length / 3);
      for (let i = 0; i < bytes.length; i++) {
        bytes[i] = parseInt(run.slice(i * 3 + 1, i * 3 + 3), 16);
      }
      return stripFormats(percentDecoder.decode(bytes));
    });
  }

  function uriCode(uri) {
    const host = authority.exec(uri);
    if (!host) return null;
    let tail = uri.slice(host[0].length);
    if (/^http/i.test(host[0])) {
      if (!tail.startsWith('/s')) return null;
      tail = tail.slice(2);
    }
    const parts = /^(?:\/([^?#\s]*))?(?:\?([^#\s]*))?(?:#(\S*))?$/.exec(tail);
    if (!parts) return null;
    const [,path = '',query = '',fragment = ''] = parts;
    let wrapped = null;
    // Split literal delimiters first. Encoded bytes belong to one component.
    function candidate(value) {
      const code = decodePercentRuns(value).trim();
      if (hasPayload(code)) return code;
      if (prefixes.some(p => code.startsWith(p)) && uri.endsWith(value)) wrapped = code;
      return null;
    }
    const hash = candidate(fragment);
    if (hash) return hash;
    for (const field of query.split('&')) {
      const equals = field.indexOf('=');
      if (equals >= 0 && !['c','code'].includes(field.slice(0,equals))) continue;
      const code = candidate(field.slice(equals + 1));
      if (code) return code;
    }
    const trimmedPath = path.replace(/[.,!?;)\]}>\u00bb"'\u201d\u2019\x60\u2026]+$/u, '');
    const cleanPath = trimmedPath.endsWith('/') ? trimmedPath.slice(0, -1) : trimmedPath;
    return (!cleanPath.includes('/') && candidate(cleanPath)) || wrapped;
  }

  function validCompatible(code) {
    try {
      SafeCodeCodec.decode(code);
      return true;
    } catch {
      return false;
    }
  }

  const CHAT_BOUNDARIES = 8;
  const MAX_WRAP_LOOKAHEAD = 3 * 1024 * 1024;
  const tokens = /[^\s\p{Z}]+/gu;

  function compactCode(text) {
    if (text.startsWith('1')) {
      // Keep invalid URL-code characters for strict rejection. Strip only
      // surrounding chat punctuation (… is iOS smart punctuation for "..."),
      // and join encoded line breaks.
      const compact = text.replace(whitespaceRuns, '');
      let end = compact.length;
      while (end && /[.,!?;)\]}>\u00bb"'\u201d\u2019\x60\u2026]/u.test(compact[end - 1])) end--;
      return compact.slice(0, end);
    }
    const prefix = prefixes.find(p => text.startsWith(p));
    let code = prefix;
    let separated = false;
    let lineBreak = false;
    let firstBreak = -1, firstSpace = -1;
    const recentBreaks = [];
    let hasRunes = false;
    for (let i = prefix.length; i < text.length; i++) {
      const c = text[i];
      if (whitespace.test(c)) {
        separated = true;
        if (c === '\r' || c === '\n') lineBreak = true;
        continue;
      }
      if (prefix === COMPAT_PREFIX) {
        if (!/[A-Za-z0-9_+%-]/.test(c)) break;
        if (separated && code.length > prefix.length) {
          if (firstBreak < 0) firstBreak = code.length;
          if (firstSpace < 0 && !lineBreak && c !== '-' && c !== '_') firstSpace = code.length;
          if (recentBreaks.length === CHAT_BOUNDARIES) recentBreaks.shift();
          recentBreaks.push(code.length);
        }
      } else {
        if (separated && hasRunes && !digitIndex.has(c)) break;
        if (!/[\p{L}\p{Nd}\p{Nl}\p{Mn}_+%-]/u.test(c) &&
            !(c === ':' && prefix === 'MIROR-SIGIL:')) break;
        if (c.charCodeAt(0) >= 128) hasRunes = true;
      }
      code += c;
      separated = false;
      lineBreak = false;
    }
    // Chat words can look like Base64URL. Bound checksum work even when
    // the payload wraps after every character, as in ShareCodeLinks.kt.
    if (firstBreak < 0 || validCompatible(code)) return code;
    for (const end of new Set([firstBreak, firstSpace, ...recentBreaks.reverse()])) {
      if (end > 0 && validCompatible(code.slice(0,end))) return code.slice(0,end);
    }
    return firstSpace < 0 ? code : code.slice(0,firstSpace);
  }

  function hasPayload(code) {
    return !code.endsWith(':') && prefixes.some(p => code.startsWith(p) && code.length > p.length);
  }

  const whitespaceRuns = /[\p{Z}\t-\r\u001c-\u001f]+/gu;
  const validToken = code => hasPayload(code) && (!code.startsWith('1') ||
    (code.length <= MAX_ASCII_CHARS && /^[0-9A-Za-z]+$/.test(code)));

  const validInput = input => typeof input === 'string' && input.length <= MAX_WRAP_LOOKAHEAD;

  function extractMirorCodeFromDeepLinkUri(uri) {
    if (!validInput(uri)) return null;
    const start = uriCode(stripFormats(uri));
    const code = start && compactCode(start);
    return code && validToken(code) ? code : null;
  }

  // Only pasted URLs can continue across whitespace. Platform callbacks still
  // require one complete URI. Decode the first payload token just once.
  function pastedUrlCandidate(initial, input, start, end = input.length) {
    if (hasPayload(initial) && !validToken(compactCode(initial))) return null;
    let tail = input.slice(start, Math.min(start + MAX_WRAP_LOOKAHEAD, end)).trimEnd();
    if (!hasPayload(initial)) {
      const first = tail.matchAll(tokens).next().value;
      if (!first) return null;
      initial += decodePercentRuns(first[0]);
      tail = tail.slice(first.index + first[0].length);
    }
    const code = compactCode(initial);
    if (!validToken(code)) return null;
    return {code, tail: initial === code ? tail : ''};
  }

  // A word of ordinary chat may also be valid Base64URL or Sigil runes.
  // Prefer an intact checksum, then try a bounded number of wrap points.
  function resolveCandidate(candidate) {
    if (!candidate?.tail) return candidate;
    const {code, tail} = candidate;
    const alphabet = code.startsWith('1') ? BASE62 : code.startsWith(COMPAT_PREFIX) ? BASE64URL : null;
    let remaining = 2 * MAX_ASCII_CHARS;
    function verify(text) {
      if (text.length > remaining) return null;
      remaining -= text.length;
      try {
        return {code:text, bytes:decodeTransport(text)};
      } catch {
        return null;
      }
    }
    let joined = code;
    const boundaries = [];
    let firstBoundary, endOfLines;
    let previousEnd = 0, previousBreak = false, explicitWrap = false;
    for (const part of tail.matchAll(tokens)) {
      if (part[0].includes('://')) break;
      const decoded = decodePercentRuns(part[0]);
      // Some pasted URLs put an encoded line break in its own token.
      // Skip the separator and let the checksum confirm the continuation.
      if (/^[\s\p{Z}]+$/u.test(decoded)) continue;
      let length = 0;
      while (length < decoded.length &&
          (alphabet ? alphabet.includes(decoded[length]) : digitIndex.has(decoded[length]))) length++;
      if (!length) break;
      const lineBreak = /[\r\n]/.test(tail.slice(previousEnd, part.index));
      if (joined.length === code.length) {
        const intact = verify(code);
        if (intact) return intact;
      } else {
        firstBoundary ??= joined.length;
        if (previousBreak && !lineBreak) endOfLines ??= joined.length;
        if (boundaries.length === CHAT_BOUNDARIES) boundaries.shift();
        boundaries.push(joined.length);
      }
      previousEnd = part.index + part[0].length;
      previousBreak = lineBreak;
      explicitWrap = lineBreak && previousEnd === tail.length && length === decoded.length;
      joined += decoded.slice(0, length);
      if (length !== decoded.length) break;
    }
    if (joined.length === code.length) return candidate;
    const full = verify(joined);
    if (full) return full;
    const ends = new Set([endOfLines, firstBoundary, ...boundaries.reverse()]);
    ends.delete(undefined);
    for (const end of [...ends].slice(0, CHAT_BOUNDARIES)) {
      if (end > remaining) continue;
      const result = verify(joined.slice(0, end));
      if (result) return result;
    }
    return {code:explicitWrap ? joined : code};
  }

  function findCandidate(input) {
    if (!validInput(input)) return null;
    input = stripFormats(input);
    const trimmed = input.trimStart();
    // Bare hashtags can be ordinary card numbers. Require a verified CRC.
    if (/^[?#](?:1|%31|[\r\n])/i.test(trimmed)) {
      const fragment = decodePercentRuns(trimmed.slice(1).trimStart());
      if (fragment.startsWith('1')) {
        const candidate = resolveCandidate(pastedUrlCandidate('1', fragment, 1));
        if (!candidate) return null;
        try {
          candidate.bytes ??= AsciiCodeCodec.decode(candidate.code);
          return candidate;
        } catch {
          return null;
        }
      }
    }
    if (/^[?#]/.test(trimmed)) input = SHARE_PAGE + trimmed;
    else if (/^\/s[/?#]/.test(trimmed)) input = SHARE_ORIGIN + trimmed;
    // A bare prefix can label a complete share link later in the message.
    let fallback = null, wrappedUrl = false, tailStart = 0, tailEnd = input.length;
    for (const token of input.matchAll(tokens)) {
      const text = token[0];
      let uri = text.replace(/^[(<\[{"'“‘\x60]*/, '').replace(/^Code:/, '');
      if (/^(?:www\.)?miror\.dog\//i.test(uri)) uri = 'https://' + uri;
      if (uri.includes('://')) {
        // An unrelated URI cannot expose a raw code or continue an earlier one.
        tailEnd = Math.min(tailEnd, token.index);
        const end = token.index + text.length;
        if (/[\r\n]/.test(input[end])) {
          const delimiterSplit = (uri.endsWith('#') || uri.endsWith('?') || uri.endsWith('=') || uri.endsWith('/')) &&
            uriCode(uri + '1') === '1';
          const hostSplit = !delimiterSplit && !uri.endsWith('/') && !/[?#]/.test(uri) && uriCode(uri + '/1') === '1';
          if (delimiterSplit || hostSplit) {
            const next = /^\s+(\S+)/.exec(input.slice(end));
            if (next && (delimiterSplit || /^[?#\/]/.test(next[1]))) {
              const joinedCode = uriCode(uri + next[1]);
              if (joinedCode) {
                const candidate = pastedUrlCandidate(joinedCode, input, end + next[0].length);
                if (candidate) return candidate;
              }
              if (delimiterSplit) continue;
            }
          }
        }
        const start = uriCode(uri);
        if (!start) continue;
        if (hasPayload(start)) {
          const candidate = pastedUrlCandidate(start, input, token.index + text.length);
          if (candidate) return candidate;
          continue;
        }
        if (fallback && hasPayload(fallback)) continue;
        fallback = start;
        wrappedUrl = true;
      } else {
        if (fallback) continue;
        const match = rawStart.exec(text);
        if (!match) continue;
        fallback = decodePercentRuns(text.slice(match.index + match[0].length));
      }
      tailStart = token.index + text.length;
      tailEnd = input.length;
    }
    if (!fallback) return null;
    if (wrappedUrl) return pastedUrlCandidate(fallback, input, tailStart, tailEnd);
    const code = compactCode(fallback + decodePercentRuns(input.slice(tailStart, tailEnd)));
    return hasPayload(code) ? {code} : null;
  }

  function extractMirorCodeFromInput(input) {
    if (!validInput(input)) return '';
    const text = stripFormats(input).trim();
    return resolveCandidate(findCandidate(input))?.code ?? (text.startsWith('1') ? compactCode(text) : text);
  }

  function isMirorShareLinkOrCode(input) {
    return findCandidate(input) !== null;
  }

  const SHARE_ORIGIN = 'https://miror.dog';
  const SHARE_PAGE = SHARE_ORIGIN + '/s/';
  const MAX_QUERY_SHARE_LINK_LENGTH = 7500;

  function buildShareLink(shareCode) {
    const prefix = SHARE_PAGE.length + 3 + shareCode.length <= MAX_QUERY_SHARE_LINK_LENGTH ? '?c=' : '#';
    return SHARE_PAGE + prefix + shareCode;
  }

  function decodeTransport(code) {
    if (code.startsWith('1')) return AsciiCodeCodec.decode(code);
    const codec = code.startsWith(COMPAT_PREFIX) ? SafeCodeCodec : SigilCodeCodec;
    return codec.decode(code);
  }

  function toCompatibleCode(code) {
    return SafeCodeCodec.encode(decodeTransport(extractMirorCodeFromInput(code)));
  }

  // Preserve the original wire bytes, including compression and extensions.
  function shareCodes(bytes, code = '') {
    const shareCode = code.startsWith('1') ? code : AsciiCodeCodec.encode(bytes);
    return {shareCode, shareLink: buildShareLink(shareCode)};
  }

  function toShareCode(code) {
    const extracted = extractMirorCodeFromInput(code);
    return shareCodes(decodeTransport(extracted), extracted).shareCode;
  }

  function formatMirorShareLink(code) {
    return buildShareLink(toShareCode(code));
  }

  const TOO_LARGE = 'Share envelope is too large';
  async function inflateStream(bytes, raw) {
    // Bound both input chunks and accumulated output. A single compressed
    // input chunk can expand by more than 1000x before the next read.
    const stream = new DecompressionStream(raw ? 'deflate-raw' : 'deflate');
    let offset = 0;
    const source = new ReadableStream({
      pull(controller) {
        if (offset >= bytes.length) return controller.close();
        controller.enqueue(bytes.subarray(offset, offset + 1024));
        offset += 1024;
      }
    });
    const reader = source.pipeThrough(stream).getReader();
    const chunks = [];
    let length = 0;
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      length += value.byteLength;
      if (length > MAX_ENVELOPE_BYTES) {
        await reader.cancel().catch(() => {});
        throw new RangeError(TOO_LARGE);
      }
      chunks.push(value);
    }
    const result = new Uint8Array(length);
    offset = 0;
    for (const chunk of chunks) {
      result.set(chunk, offset);
      offset += chunk.byteLength;
    }
    return result;
  }

  function isMS(bytes) {
    return bytes[0] === 77 && bytes[1] === 83;
  }

  function isMRSH(bytes) {
    return bytes[0] === 77 && bytes[1] === 82 && bytes[2] === 83 && bytes[3] === 72;
  }

  // RFC 1951 fixed Huffman block. System compressors make different choices
  // for the same data. Match search is bounded to 32 candidates, newest first.
  const lengthBases = [3,4,5,6,7,8,9,10,11,13,15,17,19,23,27,31,35,43,51,59,67,83,99,115,131,163,195,227,258];
  function fixedDeflate(bytes) {
    const size = bytes.length;
    const result = new Uint8Array(size + Math.ceil(size / 8) + 2);
    let at = 0, buffer = 0, bits = 0;
    function put(n, width) {
      buffer |= n << bits;
      bits += width;
      while (bits >= 8) {
        result[at++] = buffer;
        buffer >>>= 8;
        bits -= 8;
      }
    }
    function huffman(n, width) {
      let reversed = 0;
      for (let i = 0; i < width; i++) reversed = reversed * 2 + ((n >>> i) & 1);
      put(reversed, width);
    }
    function symbol(n) {
      if (n < 144) huffman(48 + n, 8);
      else if (n < 256) huffman(400 + n - 144, 9);
      else if (n < 280) huffman(n - 256, 7);
      else huffman(192 + n - 280, 8);
    }
    put(3, 3);
    const mask = size < 4096 ? 1023 : 32767;
    const head = new Int32Array(mask + 1).fill(-1);
    const chain = new Int32Array(Math.min(size, 32768));
    function insert(i) {
      if (i + 2 >= size) return -1;
      const key = ((bytes[i] * 251 + bytes[i + 1]) * 251 + bytes[i + 2]) & mask;
      const prev = head[key];
      head[key] = i;
      chain[i & 32767] = prev;
      return prev;
    }
    for (let i = 0; i < size;) {
      let prev = insert(i), length = 2, distance = 0;
      const max = Math.min(size - i, 258);
      for (let tries = 0; tries < 32 && prev >= 0 && i - prev < 32768; tries++) {
        let n = 0;
        while (n < max && bytes[i + n] === bytes[prev + n]) n++;
        if (n > length) {
          distance = i - prev;
          length = n;
          if (n === max) break;
        }
        prev = chain[prev & 32767];
      }
      if (length < 3 || (length === 3 && distance > 4096)) {
        symbol(bytes[i++]);
        continue;
      }
      let code = 0;
      while (code < 28 && lengthBases[code + 1] <= length) code++;
      symbol(257 + code);
      if (code >= 8 && code < 28) put(length - lengthBases[code], (code >>> 2) - 1);
      const x = distance - 1, extra = Math.max(0, 30 - Math.clz32(x));
      huffman(extra * 2 + (x >>> extra), 5);
      put(x & ((1 << extra) - 1), extra);
      for (let j = 1; j < length; j++) insert(i + j);
      i += length;
    }
    symbol(256);
    if (bits) result[at++] = buffer;
    return result.subarray(0, at);
  }

  const isNode = typeof module === 'object' && module.exports && typeof require === 'function';
  async function compress(bytes, raw = false) {
    check(bytes.length <= MAX_ENVELOPE_BYTES, TOO_LARGE);
    if (raw) return fixedDeflate(bytes);
    if (isNode) {
      const z = require('node:zlib');
      return new Uint8Array(z.deflateSync(bytes, {level:9}));
    }
    const source = new Blob([bytes]).stream().pipeThrough(new CompressionStream('deflate'));
    return new Uint8Array(await new Response(source).arrayBuffer());
  }

  // Safari < 16.4 and Firefox < 113 lack 'deflate-raw'. Say so instead of
  // reporting a valid link as damaged.
  const UNSUPPORTED_BROWSER = 'This browser cannot open compressed share links. Update it or open the link in the Miror app.';
  function canInflate(raw) {
    try {
      new DecompressionStream(raw ? 'deflate-raw' : 'deflate');
      return true;
    } catch {
      return false;
    }
  }

  async function decompress(bytes, raw = false) {
    check(bytes.length <= MAX_ENVELOPE_BYTES, TOO_LARGE);
    if (!isNode && !canInflate(raw)) throw new Error(UNSUPPORTED_BROWSER);
    // Both native platforms require one complete zlib stream. Node can
    // silently leave a second stream or junk unread, so inspect consumption.
    let result;
    try {
      if (!isNode) return await inflateStream(bytes, raw);
      const z = require('node:zlib');
      result = (raw ? z.inflateRawSync : z.inflateSync)(bytes, { maxOutputLength: MAX_ENVELOPE_BYTES, info: true });
    } catch (error) {
      if (error.code === 'ERR_BUFFER_TOO_LARGE' || error.message === TOO_LARGE) {
        throw new RangeError(TOO_LARGE);
      }
      if (error.code === 'Z_BUF_ERROR' || !bytes.length) throw new Error(INCOMPLETE);
      throw new Error('Incomplete or damaged compressed share code');
    }
    check(result.engine.bytesWritten === bytes.length, 'Trailing bytes after compressed share payload');
    return result.buffer;
  }

  // The 32-bit interval times a model total of at most 2^20 is exact.
  // Integer division cannot round across a boundary. The distance to the
  // next integer is at least 1/divisor, larger than half a binary64 ULP.
  const ARITHMETIC_MASK = 0xFFFFFFFF;
  const ARITHMETIC_HALF = 0x80000000;
  const ARITHMETIC_QUARTER = 0x40000000;
  const ARITHMETIC_THREE_QUARTER = 0xC0000000;
  const MAX_ARITHMETIC_TOTAL = 1 << 20;
  const ADAPTIVE_RESCALE_TOTAL = 1 << 15;
  const MAX_PENDING_BITS = 4 * 1024 * 1024;
  const MAX_SYNTHETIC_BITS = 64;
  const MAX_GAMMA_ZEROS = 30;
  const MAX_RICE_QUOTIENT = 1_000_000;
  const utf8 = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true });
  const encoder = new TextEncoder();

  // Both directions apply the same integer division and renormalization.
  // Only the treatment of a shifted bit differs between reader and writer.
  class ArithmeticCoder {
    constructor() {
      this.low = 0;
      this.high = ARITHMETIC_MASK;
    }

    consume(start, end, total) {
      check(start >= 0 && start < end && end <= total, 'Invalid arithmetic interval');
      const span = this.high - this.low + 1;
      this.high = this.low + Math.floor(span * end / total) - 1;
      this.low += Math.floor(span * start / total);
      while (true) {
        let offset;
        if (this.high < ARITHMETIC_HALF) offset = 0;
        else if (this.low >= ARITHMETIC_HALF) offset = ARITHMETIC_HALF;
        else if (this.low >= ARITHMETIC_QUARTER && this.high < ARITHMETIC_THREE_QUARTER) {
          offset = ARITHMETIC_QUARTER;
        } else break;
        this.low = (this.low - offset) * 2;
        this.high = (this.high - offset) * 2 + 1;
        this.shift(offset);
      }
    }
  }

  function canonicalUtf8(value, limit = MAX_VALUE_BYTES) {
    check(typeof value === 'string', 'Expected a string in shared text');
    check(value.length <= limit, 'UTF-8 value is too long');
    // TextEncoder silently replaces lone UTF-16 surrogates. Kotlin rejects them.
    check(!/[\ud800-\udfff]/u.test(value), 'Unpaired surrogate in shared text');
    const bytes = encoder.encode(value);
    check(bytes.length <= limit, 'UTF-8 value is too long');
    return bytes;
  }

  class ArithmeticEncoder extends ArithmeticCoder {
    constructor() {
      super();
      this.bytes = [];
      this.position = 0;
      this.pending = 0;
    }

    write(bit) {
      const pos = this.position++;
      check(pos < MAX_CORE_BYTES * 8, 'Adaptive identity core is too large');
      if (!(pos & 7)) this.bytes.push(0);
      this.bytes[pos >>> 3] |= bit << (7 - (pos & 7));
    }

    emit(bit) {
      this.write(bit);
      while (this.pending) {
        this.write(bit ^ 1);
        this.pending--;
      }
    }

    shift(offset) {
      if (offset === ARITHMETIC_QUARTER) {
        check(++this.pending <= MAX_PENDING_BITS, 'Arithmetic pending run is too long');
      } else {
        this.emit(offset === ARITHMETIC_HALF ? 1 : 0);
      }
    }

    encode(start, end, total) {
      check(total >= 1 && total <= MAX_ARITHMETIC_TOTAL, 'Invalid arithmetic total');
      this.consume(start, end, total);
    }

    bit(value) {
      this.encode(value, value + 1, 2);
    }

    fixed(value, width) {
      check(width >= 0 && width <= 31 && value >= 0 && value < 2 ** width, 'Invalid fixed field');
      for (let i = width - 1; i >= 0; i--) this.bit((value >>> i) & 1);
    }

    gamma(value) {
      check(Number.isInteger(value) && value >= 1 && value <= MAX_INT, 'Invalid gamma value');
      const width = 32 - Math.clz32(value);
      for (let i = 1; i < width; i++) this.bit(0);
      this.fixed(value, width);
    }

    rice(value, parameter) {
      check(value >= 1 && value <= MAX_INT && parameter >= 0 && parameter <= 30, 'Invalid Rice value');
      const quotient = (value - 1) >>> parameter;
      check(quotient <= MAX_RICE_QUOTIENT, 'Rice quotient is too long');
      for (let i = 0; i < quotient; i++) this.bit(0);
      this.bit(1);
      this.fixed((value - 1) & ((1 << parameter) - 1), parameter);
    }

    text(value) {
      const bytes = canonicalUtf8(value);
      this.gamma(bytes.length + 1);
      for (const byte of bytes) this.fixed(byte, 8);
    }

    subset(total, positions) {
      check(total >= 0 && total <= MAX_SUBSET_ITEMS, 'Invalid subset size');
      check(positions.every((p, i) => p >= 0 && p < total && (!i || p > positions[i - 1])),
        'Invalid subset positions');
      let index = 0;
      for (let i = 0; index < positions.length; i++) {
        const count = positions.length - index;
        const remaining = total - i;
        if (count === remaining) break;
        if (positions[index] === i) {
          this.encode(0, count, remaining);
          index++;
        } else {
          this.encode(count, remaining, remaining);
        }
      }
    }

    composition(counts) {
      if (counts.length < 2) return;
      let total = 0;
      const boundaries = counts.map(count => (total += count) - 1);
      boundaries.pop();
      this.subset(total - 1, boundaries);
    }

    finish(short = false) {
      // Renormalization always leaves 1/2 inside the interval. Schema 7
      // chooses that point with a single 1 followed by pending zeros.
      if (short) {
        this.emit(1);
        return Uint8Array.from(this.bytes);
      }
      this.pending++;
      this.emit(this.low < ARITHMETIC_QUARTER ? 0 : 1);
      return Uint8Array.from(this.bytes);
    }
  }

  class ArithmeticDecoder extends ArithmeticCoder {
    constructor(bytes, start = 0) {
      super();
      this.bytes = bytes;
      this.position = start;
      this.code = 0;
      for (let i = 0; i < 32; i++) this.code = this.code * 2 + this.read();
    }

    read() {
      const pos = this.position++;
      if (pos >= this.bytes.length * 8) {
        check(pos < this.bytes.length * 8 + MAX_SYNTHETIC_BITS, INCOMPLETE);
        return 0;
      }
      return (this.bytes[pos >>> 3] >>> (7 - (pos & 7))) & 1;
    }

    shift(offset) {
      this.code = (this.code - offset) * 2 + this.read();
    }

    requireFinished(short = false) {
      // Each shift accounts for one output bit. The 32-bit lookahead must
      // end on finish()'s 01 or 10, with only zero padding to the byte boundary.
      const terminal = !short && this.low < ARITHMETIC_QUARTER ? ARITHMETIC_QUARTER : ARITHMETIC_HALF;
      const synthetic = this.position - this.bytes.length * 8;
      const max = short ? 31 : 30;
      check(synthetic <= max, INCOMPLETE);
      check(synthetic >= max - 7 && this.code === terminal,
        'Invalid arithmetic termination or trailing data');
    }

    scaledValue(total) {
      check(total >= 1 && total <= MAX_ARITHMETIC_TOTAL, 'Invalid arithmetic total');
      check(this.code >= this.low && this.code <= this.high, 'Invalid arithmetic code');
      const span = this.high - this.low + 1;
      return Math.floor(((this.code - this.low + 1) * total - 1) / span);
    }

    bit() {
      const bit = this.scaledValue(2);
      this.consume(bit, bit + 1, 2);
      return bit;
    }

    fixed(width) {
      let result = 0;
      for (let i = 0; i < width; i++) result = result * 2 + this.bit();
      return result;
    }

    gamma() {
      let zeros = 0;
      while (!this.bit()) check(++zeros <= MAX_GAMMA_ZEROS, 'Gamma value is too long');
      return 2 ** zeros + this.fixed(zeros);
    }

    rice(parameter) {
      let quotient = 0;
      while (!this.bit()) check(++quotient <= MAX_RICE_QUOTIENT, 'Rice quotient is too long');
      return quotient * 2 ** parameter + this.fixed(parameter) + 1;
    }

    text(maxBytes = MAX_VALUE_BYTES) {
      const size = this.gamma() - 1;
      check(size <= maxBytes, 'UTF-8 value is too long');
      const bytes = new Uint8Array(size);
      for (let i = 0; i < size; i++) bytes[i] = this.fixed(8);
      return utf8.decode(bytes);
    }

    // k-of-n bitmap. Forced positions at either extreme consume no bits.
    subset(total, count) {
      check(total <= MAX_SUBSET_ITEMS && count >= 0 && count <= total, 'Invalid subset size');
      const result = [];
      for (let i = 0; i < total && count; i++) {
        const remaining = total - i;
        if (remaining === count) {
          result.push(i);
          count--;
        } else if (this.scaledValue(remaining) < count) {
          this.consume(0, count, remaining);
          result.push(i);
          count--;
        } else {
          this.consume(count, remaining, remaining);
        }
      }
      check(count === 0, 'Incomplete subset');
      return result;
    }

    sparse(total) {
      return this.subset(total, this.gamma() - 1);
    }

    composition(total, parts) {
      if (parts === 0 && total === 0) return [];
      check(parts > 0 && parts <= total, 'Invalid composition');
      const boundaries = this.subset(total - 1, parts - 1);
      boundaries.push(total - 1);
      return boundaries.map((end, i) => end - (i ? boundaries[i - 1] : -1));
    }
  }

  class AdaptiveModel {
    constructor(size) {
      check(size >= 1 && size < ADAPTIVE_RESCALE_TOTAL, 'Invalid model size');
      this.total = size;
      this.counts = new Uint16Array(size).fill(1);
    }

    increment(symbol) {
      this.counts[symbol]++;
      if (++this.total >= ADAPTIVE_RESCALE_TOTAL) {
        this.total = 0;
        for (let i = 0; i < this.counts.length; i++) {
          this.counts[i] = (this.counts[i] + 1) >>> 1;
          this.total += this.counts[i];
        }
      }
    }

    encode(writer, symbol) {
      check(symbol >= 0 && symbol < this.counts.length, 'Invalid adaptive symbol');
      let low = 0;
      for (let i = 0; i < symbol; i++) low += this.counts[i];
      writer.encode(low, low + this.counts[symbol], this.total);
      this.increment(symbol);
    }

    decode(decoder) {
      const target = decoder.scaledValue(this.total);
      let low = 0;
      for (let i = 0; i < this.counts.length; i++) {
        const high = low + this.counts[i];
        if (target < high) {
          decoder.consume(low, high, this.total);
          this.increment(i);
          return i;
        }
        low = high;
      }
      throw new Error('Invalid adaptive symbol');
    }
  }

  // Valid UTF-8 byte order equals Unicode scalar order, even where UTF-16
  // ordering differs (supplementary characters vs. high BMP characters).
  function compareUtf8(a, b) {
    if (a === b) return 0;
    if (a === null) return -1;
    if (b === null) return 1;
    for (let i = 0; i < Math.min(a.length, b.length); i++) {
      const left = a.codePointAt(i);
      const right = b.codePointAt(i);
      if (left !== right) return left - right;
      if (left > 0xffff) i++;
    }
    return a.length - b.length;
  }

  // Each dictionary keeps separate class and symbol models. Every remainder
  // resets the preceding class to START (3), preserving the learned counts.
  function dictionaryModels(isSet) {
    const end = isSet ? 3 : 2;
    const contexts = Array.from({ length: 4 }, () => new AdaptiveModel(end + 1));
    const first = new AdaptiveModel(26);
    const second = new AdaptiveModel(isSet ? 10 : 26);
    const lcp = new AdaptiveModel(16);
    return { end, contexts, first, second, lcp };
  }

  function commonPrefixLength(left, right) {
    let i = 0;
    while (i < left.length && i < right.length && left[i] === right[i]) i++;
    return i;
  }

  // Charge both directions for the expanded dictionaries and grouped IDs
  // in characters, and for the full UTF-8 byte length of each generic ID.
  function identityBudget() {
    let remaining = MAX_TOTAL_IDENTITY_CHARS;
    return amount => {
      remaining -= amount;
      check(remaining >= 0, 'Decoded identity data is too large');
    };
  }

  function encodeDictionary(writer, values, isSet, spend) {
    writer.gamma(values.length + 1);
    const { end, contexts, first, second, lcp } = dictionaryModels(isSet);
    let previous = '';
    for (const value of values) {
      spend(value.length);
      const shared = commonPrefixLength(previous, value);
      lcp.encode(writer, Math.min(15, shared));
      if (shared >= 15) writer.gamma(shared - 14);
      let context = 3;
      for (let i = shared; i < value.length; i++) {
        const code = value.charCodeAt(i);
        // Set IDs use lowercase, digit, dot. Prefixes use uppercase, lowercase.
        const kind = isSet ? (code === 46 ? 2 : code < 97 ? 1 : 0) : (code < 97 ? 0 : 1);
        contexts[context].encode(writer, kind);
        if (kind === 0) first.encode(writer, code - (isSet ? 97 : 65));
        if (kind === 1) second.encode(writer, code - (isSet ? 48 : 97));
        context = kind;
      }
      contexts[context].encode(writer, end);
      previous = value;
    }
  }

  function dictionary(decoder, count, isSet, spend) {
    const maxLength = isSet ? MAX_SET_ID_CHARS : MAX_PREFIX_CHARS;
    const { end, contexts, first, second, lcp } = dictionaryModels(isSet);
    const result = [];
    let previous = '';
    for (let i = 0; i < count; i++) {
      const symbol = lcp.decode(decoder);
      const shared = symbol === 15 ? decoder.gamma() + 14 : symbol;
      check(shared <= previous.length, 'Invalid dictionary prefix length');
      let value = previous.slice(0, shared);
      let context = 3;
      while (true) {
        context = contexts[context].decode(decoder);
        if (context === end) break;
        check(value.length < maxLength, 'Dictionary entry is too long');
        if (context === 0) value += String.fromCharCode((isSet ? 97 : 65) + first.decode(decoder));
        else if (context === 1) value += String.fromCharCode((isSet ? 48 : 97) + second.decode(decoder));
        else value += '.';
      }
      check(!isSet || value.length > 0, 'Empty set ID');
      check(!i || previous < value, 'Dictionary entries must be strictly ascending');
      spend(value.length);
      result.push(value);
      previous = value;
    }
    return result;
  }

  function classifySet(setId, suffixes) {
    const literals = [];
    const candidates = new Map();
    for (const suffix of suffixes) {
      const match = /^([a-zA-Z]*)([0-9]{1,10})$/.exec(suffix);
      if (!match || Number(match[2]) > MAX_INT) {
        literals.push(suffix);
        continue;
      }
      const [, prefix, digits] = match;
      if (!candidates.has(prefix)) candidates.set(prefix, []);
      candidates.get(prefix).push({ suffix, digits, number: Number(digits) });
    }
    const runs = [];
    for (const prefix of [...candidates.keys()].sort(compareUtf8)) {
      // Every spelling of a colliding number (e.g. TG4 and TG04) is literal.
      const sorted = byNumber(candidates.get(prefix), value => value.number);
      const values = [];
      for (let i = 0; i < sorted.length; i++) {
        const value = sorted[i];
        if (value.number === sorted[i - 1]?.number || value.number === sorted[i + 1]?.number) {
          literals.push(value.suffix);
        } else values.push(value);
      }
      if (!values.length) continue;
      // One unsafe gap sends the whole remaining run through the literal lane.
      const safe = values.every(({number}, i) => {
        const encoded = i ? number - values[i - 1].number - 1 : number;
        return (encoded >>> (i ? 4 : 6)) <= MAX_RICE_QUOTIENT;
      });
      if (safe) runs.push({ prefix, values });
      else for (const value of values) literals.push(value.suffix);
    }
    check(runs.length <= MAX_RUNS_PER_SET, 'Too many numeric runs in one set');
    return { setId, count: suffixes.length, runs, literals: orderedText(literals) };
  }

  function encodeIdentities(writer, ids) {
    check(ids.length <= MAX_IDENTITIES, 'Too many transmitted identities');
    const spend = identityBudget();
    const groups = new Map();
    const generic = [];
    for (const id of ids) {
      const separator = id.indexOf('-');
      const setId = id.slice(0, separator);
      if (separator <= 0 || /[^a-z0-9.]/.test(setId)) {
        generic.push(id);
      } else {
        spend(id.length);
        if (!groups.has(setId)) groups.set(setId, []);
        groups.get(setId).push(id.slice(separator + 1));
      }
    }
    check(groups.size <= MAX_SETS, 'Too many grouped sets');
    const setIds = [...groups.keys()].sort(compareUtf8);
    const sets = setIds.map(id => classifySet(id, groups.get(id)));
    const prefixes = [...new Set(sets.flatMap(set => set.runs.map(run => run.prefix)))].sort(compareUtf8);
    check(prefixes.length <= MAX_PREFIXES, 'Too many grouped prefixes');
    const prefixIndex = new Map(prefixes.map((prefix, i) => [prefix, i]));

    writer.bit(generic.length ? 1 : 0);
    writer.gamma(ids.length + 1);
    if (generic.length) writer.gamma(generic.length);
    encodeDictionary(writer, setIds, true, spend);
    writer.composition(sets.map(set => set.count));
    encodeDictionary(writer, prefixes, false, spend);

    const hasLiterals = new AdaptiveModel(2);
    const runModel = new AdaptiveModel(8);
    const prefixModel = new AdaptiveModel(Math.max(1, prefixes.length));
    for (const { literals, runs } of sets) {
      hasLiterals.encode(writer, literals.length ? 1 : 0);
      if (literals.length) writer.gamma(literals.length);
      runModel.encode(writer, Math.min(7, runs.length));
      if (runs.length >= 7) writer.gamma(runs.length - 6);
      for (const run of runs) prefixModel.encode(writer, prefixIndex.get(run.prefix));
      writer.composition(runs.map(run => run.values.length));
    }

    const ordered = [];
    const paddingModel = new AdaptiveModel(2);
    for (const { setId, runs, literals } of sets) {
      for (const { values } of runs) {
        let previous = -1;
        for (const { number, digits, suffix } of values) {
          writer.rice(number - previous, previous < 0 ? 6 : 4);
          previous = number;
          const padding = digits.length - String(number).length;
          paddingModel.encode(writer, padding ? 1 : 0);
          if (padding) writer.gamma(padding);
          ordered.push(setId + '-' + suffix);
        }
      }
      for (const suffix of literals) {
        writer.text(suffix);
        ordered.push(setId + '-' + suffix);
      }
    }

    const byteModel = new AdaptiveModel(256);
    let previous = new Uint8Array(0);
    for (const id of orderedText(generic)) {
      const bytes = canonicalUtf8(id, MAX_ID_BYTES);
      spend(bytes.length);
      const shared = commonPrefixLength(previous, bytes);
      writer.gamma(shared + 1);
      writer.gamma(bytes.length - shared + 1);
      for (let i = shared; i < bytes.length; i++) byteModel.encode(writer, bytes[i]);
      previous = bytes;
      ordered.push(id);
    }
    return ordered;
  }

  function groupedIdentities(decoder, count, spend) {
    const setCount = decoder.gamma() - 1;
    check(setCount <= MAX_SETS && setCount <= count, 'Too many transmitted sets');
    const sets = dictionary(decoder, setCount, true, spend);
    const setCounts = decoder.composition(count, setCount);
    const prefixCount = decoder.gamma() - 1;
    check(prefixCount <= MAX_PREFIXES, 'Too many transmitted prefixes');
    const prefixes = dictionary(decoder, prefixCount, false, spend);
    const hasLiterals = new AdaptiveModel(2);
    const runModel = new AdaptiveModel(8);
    const prefixModel = new AdaptiveModel(Math.max(1, prefixCount));

    // The complete run layout precedes the first numeric or literal value.
    const shapes = sets.map((setId, i) => {
      const literals = hasLiterals.decode(decoder) ? decoder.gamma() : 0;
      check(literals <= setCounts[i], 'Too many literal suffixes');
      const numeric = setCounts[i] - literals;
      const symbol = runModel.decode(decoder);
      const runs = symbol === 7 ? decoder.gamma() + 6 : symbol;
      check(runs <= MAX_RUNS_PER_SET && runs <= prefixCount && runs <= numeric, 'Invalid run count');
      const labels = [];
      let previous = -1;
      for (let j = 0; j < runs; j++) {
        const index = prefixModel.decode(decoder);
        check(index > previous, 'Run prefixes must be strictly ascending');
        labels.push(prefixes[index]);
        previous = index;
      }
      return { setId, literals, labels, sizes: decoder.composition(numeric, runs) };
    });

    const paddingModel = new AdaptiveModel(2);
    const ids = [];
    for (const { setId, literals, labels, sizes } of shapes) {
      function append(suffix) {
        const id = setId + '-' + suffix;
        spend(id.length);
        check(encoder.encode(id).length <= MAX_ID_BYTES, 'Card ID is too long');
        ids.push(id);
      }
      labels.forEach((prefix, run) => {
        let number = 0;
        for (let j = 0; j < sizes[run]; j++) {
          number = j === 0 ? decoder.rice(6) - 1 : number + decoder.rice(4);
          check(number <= MAX_INT, 'Numeric suffix overflow');
          const digits = String(number);
          const padding = paddingModel.decode(decoder) ? decoder.gamma() : 0;
          check(digits.length + padding <= MAX_NUMERIC_DIGITS, 'Invalid suffix width');
          append(prefix + '0'.repeat(padding) + digits);
        }
      });
      for (let j = 0; j < literals; j++) append(decoder.text(MAX_ID_BYTES));
    }
    check(ids.length === count, 'Identity count mismatch');
    return ids;
  }

  function decodeIdentities(decoder) {
    const hasGeneric = decoder.bit();
    const count = decoder.gamma() - 1;
    check(count <= MAX_IDENTITIES, 'Too many transmitted identities');
    const genericCount = hasGeneric ? decoder.gamma() : 0;
    check(genericCount <= count, 'Too many generic identities');

    const spend = identityBudget();
    const ids = groupedIdentities(decoder, count - genericCount, spend);

    // Generic front coding shares arbitrary bytes, even part of a UTF-8 scalar.
    const byteModel = new AdaptiveModel(256);
    let previous = new Uint8Array(0);
    for (let i = 0; i < genericCount; i++) {
      const shared = decoder.gamma() - 1;
      check(shared <= previous.length, 'Invalid generic prefix length');
      const size = shared + decoder.gamma() - 1;
      check(size <= MAX_ID_BYTES, 'Card ID is too long');
      spend(size);
      const bytes = new Uint8Array(size);
      bytes.set(previous.subarray(0, shared));
      for (let j = shared; j < size; j++) bytes[j] = byteModel.decode(decoder);
      const id = utf8.decode(bytes);
      check(/[^\p{Z}\t-\r\u001c-\u001f]/u.test(id), 'Blank card ID');
      check(!i || compareUtf8(ids[ids.length - 1], id) < 0, 'Generic IDs must be strictly ascending');
      ids.push(id);
      previous = bytes;
    }
    check(new Set(ids).size === count, 'Duplicate card identity');
    return ids;
  }

  // Stable, iterative MSD radix ordering for large collections. Bucket zero
  // ends a key. No recursion or whole-binder integer conversion.
  function ordered(values, compare, key) {
    if (values.length < 128) return values.sort(compare);
    const keys = values.map(key);
    const order = Uint32Array.from(values, (_, i) => i);
    const scratch = new Uint32Array(order.length);
    const counts = new Uint32Array(257), offsets = new Uint32Array(257);
    const pending = [[0, order.length, 0]];
    while (pending.length) {
      const [from, end, depth] = pending.pop();
      const bucket = i => {
        const bytes = keys[order[i]];
        return depth === bytes.length ? 0 : bytes[depth] + 1;
      };
      const first = bucket(from);
      let i = from + 1;
      while (i < end && bucket(i) === first) i++;
      if (i === end) {
        if (first) pending.push([from, end, depth + 1]);
        continue;
      }
      counts.fill(0);
      for (let i = from; i < end; i++) counts[bucket(i)]++;
      let start = from;
      for (let b = 0; b < counts.length; b++) {
        offsets[b] = start;
        if (b && counts[b] > 1) pending.push([start, start + counts[b], depth + 1]);
        start += counts[b];
      }
      for (let i = from; i < end; i++) scratch[offsets[bucket(i)]++] = order[i];
      order.set(scratch.subarray(from, end), from);
    }
    return Array.from(order, i => values[i]);
  }

  const orderedText = values => ordered(values, compareUtf8, s => encoder.encode(s));
  function byNumber(values, number) {
    return ordered(values, (a,b) => number(a) - number(b), item => {
      const n = number(item);
      return Uint8Array.of(n >>> 24, n >>> 16, n >>> 8, n);
    });
  }

  // Encode the comparator's tuple order. Escape embedded NULs so every
  // field sorts before a longer field which has the same prefix.
  function rowKey(row) {
    const field = s => s.replaceAll('\0', '\0\x01') + '\0\0';
    return encoder.encode(field(row.cardId) + field(row.printingType) +
      (row.isFirstEdition ? '1' : '0') + (row.isGraded ? '1' : '0') +
      String.fromCharCode((row.gradeScoreTenths ?? -1) + 1) +
      (row.rawCondition === null ? '0' : '1' + field(row.rawCondition)) +
      row.variantTags.map(field).join(''));
  }

  function comparePhysical(a, b) {
    const order = compareUtf8(a.cardId, b.cardId)
      || compareUtf8(a.printingType, b.printingType)
      || a.isFirstEdition - b.isFirstEdition
      || a.isGraded - b.isGraded
      || (a.gradeScoreTenths ?? -1) - (b.gradeScoreTenths ?? -1)
      || compareUtf8(a.rawCondition, b.rawCondition);
    if (order) return order;
    const left = a.variantTags;
    const right = b.variantTags;
    for (let i = 0; i < Math.min(left.length, right.length); i++) {
      const diff = compareUtf8(left[i], right[i]);
      if (diff) return diff;
    }
    return left.length - right.length;
  }

  const PRINTING_VALUES = ['Standard', 'Holo', 'Rev Holo', 'Reverse Holo'];
  const CONDITION_VALUES = ['NM', 'LP', 'MP', 'HP', 'DMG', null];

  // Mirror the viewer limit before sorting or expanding shared strings for display.
  function rowTextBudget() {
    let remaining = 8 * 1024 * 1024;
    return row => {
      remaining -= row.cardId.length + row.printingType.length + (row.rawCondition?.length || 0);
      for (const tag of row.variantTags) remaining -= tag.length + 1;
      check(remaining >= 0, 'Binder exceeds the 8,388,608-character row limit. Share it in smaller binders.');
    };
  }

  // Accept the viewer's flat rows as well as Kotlin's variant and condition
  // objects. Defaults apply only to omitted fields. A null condition is data.
  function normalizeRows(entries) {
    check(Array.isArray(entries) && entries.length <= MAX_SOURCE_ROWS, 'Invalid share row count');
    const unique = new Map();
    const spend = rowTextBudget();
    let tagCount = 0;
    for (const entry of entries) {
      const { cardId, quantity = 1 } = entry;
      const { printingType = 'Standard', isFirstEdition = false, variantTags = [] } = entry.variant ?? entry;
      const { isGraded = false, gradeScoreTenths = null, rawCondition = 'NM' } = entry.condition ?? entry;
      canonicalUtf8(cardId, MAX_ID_BYTES);
      check(/[^\p{Z}\t-\r\u001c-\u001f]/u.test(cardId), 'Blank card ID');
      check(Number.isInteger(quantity) && quantity > 0 && quantity <= MAX_INT, 'Invalid share quantity');
      check(typeof isFirstEdition === 'boolean' && typeof isGraded === 'boolean', 'Invalid share flags');
      check(gradeScoreTenths === null || isGraded, 'A grade score requires a graded entry');
      check(gradeScoreTenths === null || (Number.isInteger(gradeScoreTenths) &&
        gradeScoreTenths >= 0 && gradeScoreTenths <= 100), 'Grade score is out of range');
      canonicalUtf8(printingType);
      if (rawCondition !== null) canonicalUtf8(rawCondition);
      check(Array.isArray(variantTags), 'Invalid variant tags');
      const tags = [...new Set(variantTags)];
      check(tags.length <= MAX_TAGS_PER_ROW, 'Too many variant tags on one row');
      for (const tag of tags) canonicalUtf8(tag);
      tags.sort(compareUtf8);
      const row = { cardId, printingType, isFirstEdition, isGraded, gradeScoreTenths, rawCondition, variantTags: tags };
      const key = JSON.stringify(row);
      const existing = unique.get(key);
      if (existing) {
        existing.quantity += quantity;
        check(existing.quantity <= MAX_INT, 'Aggregated share quantity overflow');
      } else {
        spend(row);
        tagCount += tags.length;
        check(tagCount <= MAX_TOTAL_TAGS, 'Too many variant tags');
        check(unique.size < MAX_PHYSICAL_ROWS, 'Too many physical rows');
        unique.set(key, { ...row, quantity });
      }
    }
    return ordered([...unique.values()], comparePhysical, rowKey);
  }

  function encodePhysicalRows(writer, counts, rows) {
    const multiple = rows.length !== counts.length;
    writer.bit(multiple ? 1 : 0);
    if (multiple) {
      writer.gamma(rows.length - counts.length + 1);
      writer.composition(counts);
    }
    function column(name, values) {
      const model = new AdaptiveModel(values.length + 1);
      for (const row of rows) {
        const symbol = values.indexOf(row[name]);
        model.encode(writer, symbol < 0 ? values.length : symbol);
        if (symbol < 0) writer.text(row[name]);
      }
    }
    column('printingType', PRINTING_VALUES);
    column('rawCondition', CONDITION_VALUES);

    function sparse(matches) {
      const positions = [];
      rows.forEach((row, i) => { if (matches(row)) positions.push(i); });
      writer.gamma(positions.length + 1);
      writer.subset(rows.length, positions);
      return positions;
    }
    sparse(row => row.isFirstEdition);
    const scoreModel = new AdaptiveModel(2);
    for (const i of sparse(row => row.isGraded)) {
      const score = rows[i].gradeScoreTenths;
      scoreModel.encode(writer, score === null ? 0 : 1);
      if (score !== null) writer.gamma(score + 1);
    }
    for (const i of sparse(row => row.quantity !== 1)) writer.gamma(rows[i].quantity - 1);
    for (const i of sparse(row => row.variantTags.length)) {
      writer.gamma(rows[i].variantTags.length);
      for (const tag of rows[i].variantTags) writer.text(tag);
    }
  }

  function decodePhysicalRows(decoder, ids) {
    let counts;
    if (decoder.bit()) {
      const total = ids.length + decoder.gamma() - 1;
      check(total <= MAX_PHYSICAL_ROWS, 'Too many physical rows');
      check(ids.length && total > ids.length, 'Invalid physical row composition');
      counts = decoder.composition(total, ids.length);
    }
    const rows = [];
    ids.forEach((cardId, i) => {
      const count = counts ? counts[i] : 1;
      for (let j = 0; j < count; j++) {
        rows.push({
          cardId, quantity: 1, printingType: '', isFirstEdition: false,
          isGraded: false, gradeScoreTenths: null, rawCondition: null, variantTags: []
        });
      }
    });

    function column(name, values) {
      const model = new AdaptiveModel(values.length + 1);
      for (const row of rows) {
        const symbol = model.decode(decoder);
        row[name] = symbol < values.length ? values[symbol] : decoder.text();
      }
    }
    column('printingType', PRINTING_VALUES);
    column('rawCondition', CONDITION_VALUES);
    for (const i of decoder.sparse(rows.length)) rows[i].isFirstEdition = true;
    const scoreModel = new AdaptiveModel(2);
    for (const i of decoder.sparse(rows.length)) {
      rows[i].isGraded = true;
      if (scoreModel.decode(decoder)) {
        const score = decoder.gamma() - 1;
        check(score <= 100, 'Grade score is out of range');
        rows[i].gradeScoreTenths = score;
      }
    }
    for (const i of decoder.sparse(rows.length)) {
      const quantity = decoder.gamma() + 1;
      check(quantity <= MAX_INT, 'Quantity overflow');
      rows[i].quantity = quantity;
    }
    let totalTags = 0;
    for (const i of decoder.sparse(rows.length)) {
      const count = decoder.gamma();
      totalTags += count;
      check(count <= MAX_TAGS_PER_ROW && totalTags <= MAX_TOTAL_TAGS, 'Too many variant tags');
      const tags = rows[i].variantTags;
      for (let j = 0; j < count; j++) {
        const tag = decoder.text();
        check(!j || compareUtf8(tags[j - 1], tag) < 0, 'Variant tags are not canonical');
        tags.push(tag);
      }
    }

    // Each physical variant must already aggregate all its copies into quantity.
    rows.forEach(rowTextBudget());
    const canonical = ordered(rows, comparePhysical, rowKey);
    for (let i = 1; i < canonical.length; i++) {
      check(comparePhysical(canonical[i - 1], canonical[i]) !== 0, 'Duplicate physical entries');
    }
    return canonical;
  }

  function uleb(value) {
    check(Number.isInteger(value) && value >= 0 && value <= MAX_INT, 'Invalid ULEB128 integer');
    const bytes = [];
    while (value >= 128) {
      bytes.push((value & 127) | 128);
      value >>>= 7;
    }
    bytes.push(value);
    return bytes;
  }

  class EnvelopeReader {
    constructor(bytes) {
      this.bytes = bytes;
      this.position = 0;
    }

    read(size) {
      const start = this.position;
      this.position += size;
      check(this.position <= this.bytes.length, INCOMPLETE);
      return this.bytes.subarray(start, this.position);
    }

    uleb() {
      return readUleb(() => this.read(1)[0]);
    }
  }

  function readUleb(read) {
    let value = 0;
    for (let i = 0; i < 5; i++) {
      const byte = read();
      value += (byte & 127) * 2 ** (7 * i);
      if (byte < 128) {
        check(value <= MAX_INT, 'ULEB128 overflow');
        check(i === 0 || byte !== 0, 'Noncanonical ULEB128');
        return value;
      }
    }
    throw new Error('ULEB128 is too long');
  }

  // Schema 7 uses the same arithmetic engine as 6. A table stores the
  // byte LCP, then the suffix length and bytes. Decode only the joined bytes.
  const CURRENT_SCHEMA_VERSION = 7;
  const PRODUCT = 'variant:product:';
  const PRODUCT_TAG = /^variant:product:([1-9][0-9]{0,11})$/;
  const PRINTINGS_V7 = PRINTING_VALUES.slice(0, 3);

  // Exact common values need no literal length. Remaining tags can use
  // a prefix, the preceding UTF-8 bytes, or a fully literal escape.
  const tagTokens = ['variant:type:normal','variant:type:holo','variant:type:reverse',
    'variant:stamp:30th-anniversary','variant:normal-type',
    ...['de','en','fr','es','it','pt','ja','ko','zh'].flatMap(lang => ['variant:language:' + lang, 'lang:' + lang])];
  const tagPrefixes = ['', 'variant:language:', 'variant:type:', 'variant:stamp:', 'variant:pricekey:',
    'variant:product:', 'variant:', 'grade:PSA:', 'grade:CGC:', 'grade:BGS:', 'lang:'].map(value => canonicalUtf8(value));

  // Choose the narrowest shared alphabet once per identity table.
  const idAlphabets = ['0123456789abcdef', '0123456789abcdefghijklmnopqrstuvwxyz.',
    BASE62 + '._-!:', ''];

  // Mixed UTF-8 tables may still contain long ASCII suffixes.
  function suffixAlphabet(w, bytes, shared) {
    const mode = idAlphabets.findIndex(chars => !chars ||
      bytes.subarray(shared).every(b => chars.includes(String.fromCharCode(b))));
    w.fixed(mode, 2);
    return idAlphabets[mode];
  }

  function writeTable(w, strings, limit, spend, tags = false, identity = false) {
    check(strings.length <= limit, 'Too many dictionary entries');
    w.gamma(strings.length + 1);
    let alphabet = '';
    if (identity && strings.length) {
      const mode = idAlphabets.findIndex(chars => !chars ||
        strings.every(value => {
          for (const c of value) if (!chars.includes(c)) return false;
          return true;
        }));
      w.fixed(mode, 2);
      alphabet = idAlphabets[mode];
    }
    let previous = null;
    for (const value of strings) {
      const bytes = canonicalUtf8(value);
      spend(bytes.length);
      const token = tags ? tagTokens.indexOf(value) : -1;
      if (token >= 0) {
        writeIndex(w, tagPrefixes.length + token, tagPrefixes.length + tagTokens.length);
        previous = bytes;
        continue;
      }
      let shared = previous ? commonPrefixLength(previous, bytes) : 0;
      const prefix = tags ? Math.max(0, tagPrefixes.findIndex(p =>
        p.length > shared && commonPrefixLength(p, bytes) === p.length)) : 0;
      if (tags) writeIndex(w, prefix, tagPrefixes.length + tagTokens.length);
      if (prefix) shared = tagPrefixes[prefix].length;
      else if (previous) w.gamma(shared + 1);
      w.gamma(bytes.length - shared + 1);
      const chars = alphabet || (bytes.length - shared >= 4 ? suffixAlphabet(w, bytes, shared) : '');
      for (let i = shared; i < bytes.length; i++) {
        if (chars) writeIndex(w, chars.indexOf(String.fromCharCode(bytes[i])), chars.length);
        else writeIndex(w, bytes[i], 256);
      }
      previous = bytes;
    }
  }

  function readTable(d, limit, spend, tags = false, identity = false) {
    const size = d.gamma() - 1;
    check(size <= limit, 'Too many dictionary entries');
    const alphabet = identity && size ? idAlphabets[d.fixed(2)] : '';
    const strings = [];
    let previous = new Uint8Array(0);
    for (let i = 0; i < size; i++) {
      const prefix = tags ? readIndex(d, tagPrefixes.length + tagTokens.length) : 0;
      if (prefix >= tagPrefixes.length) {
        const value = tagTokens[prefix - tagPrefixes.length];
        check(!i || compareUtf8(strings[i - 1], value) < 0, 'Unordered tag tokens');
        strings.push(value);
        previous = canonicalUtf8(value);
        spend(previous.length);
        continue;
      }
      const source = prefix ? tagPrefixes[prefix] : previous;
      const shared = prefix ? source.length : i ? d.gamma() - 1 : 0;
      const length = shared + d.gamma() - 1;
      check(shared <= source.length && length <= MAX_VALUE_BYTES, 'Invalid dictionary prefix or length');
      spend(length);
      const bytes = new Uint8Array(length);
      bytes.set(source.subarray(0, shared));
      const chars = alphabet || (length - shared >= 4 ? idAlphabets[d.fixed(2)] : '');
      for (let j = shared; j < length; j++) {
        bytes[j] = chars ? chars.charCodeAt(readIndex(d, chars.length)) : readIndex(d, 256);
      }
      const value = utf8.decode(bytes);
      check(!i || compareUtf8(strings[i - 1], value) < 0, 'Unordered dictionary');
      strings.push(value);
      previous = bytes;
    }
    return strings;
  }

  function writeIndex(w, index, size) {
    if (size > 1) w.encode(index, index + 1, size);
  }

  function readIndex(d, size) {
    if (size === 1) return 0;
    const index = d.scaledValue(size);
    d.consume(index, index + 1, size);
    return index;
  }

  // Code sparse gaps directly. For denser columns the remaining bitmap
  // has at most 32 slots per selected row and costs log2(C(n,k)) bits.
  function writeSubset(w, total, positions) {
    let start = 0, k = positions.length;
    while (k > 1 && total - start >= 32 * k) {
      const i = positions[positions.length - k];
      w.rice(i - start + 1, 31 - Math.clz32((total - start) / k));
      start = i + 1;
      k--;
    }
    if (k === 1) writeIndex(w, positions[positions.length - 1] - start, total - start);
    else w.subset(total - start, start ? positions.slice(-k).map(i => i - start) : positions);
  }

  function readSubset(d, total, count) {
    check(count > 0 && count <= total, 'Invalid subset count');
    const selected = [];
    let start = 0, k = count;
    while (k > 1 && total - start >= 32 * k) {
      start += d.rice(31 - Math.clz32((total - start) / k));
      check(start <= total - k + 1, 'Invalid subset gap');
      selected.push(start - 1);
      k--;
    }
    if (k === 1) selected.push(start + readIndex(d, total - start));
    else for (const i of d.subset(total - start, k)) selected.push(start + i);
    return selected;
  }

  // Schema 7 wire constants, frozen forever. Each bound predicts a prefix
  // and a range 1..M, including unused numbers. Other spellings and larger
  // numbers go through the ordinary vocabulary/literal lane.
  const STATIC_SET_IDS =
    '30th 30thc base1 base2 base3 base4 base5 base6 basep bp bw1 bw10 bw11 bw2 bw3 bw4 ' +
    'bw5 bw6 bw7 bw8 bw9 bwp cel25 cel25c col1 dc1 det1 dp1 dp2 dp3 dp4 dp5 ' +
    'dp6 dp7 dpp dv1 ecard1 ecard2 ecard3 ex1 ex10 ex11 ex12 ex13 ex14 ex15 ex16 ex2 ' +
    'ex3 ex4 ex5 ex6 ex7 ex8 ex9 fut20 g1 gym1 gym2 hgss1 hgss2 hgss3 hgss4 hsp ' +
    'mcd11 mcd12 mcd14 mcd15 mcd16 mcd17 mcd18 mcd19 mcd21 mcd22 me1 me2 me2.5 me3 me4 me5 ' +
    'me6 mep neo1 neo2 neo3 neo4 np pgo pl1 pl2 pl3 pl4 pop1 pop2 pop3 pop4 ' +
    'pop5 pop6 pop7 pop8 pop9 rsv10pt5 ru1 si1 sm1 sm10 sm11 sm115 sm12 sm2 sm3 sm35 ' +
    'sm4 sm5 sm6 sm7 sm75 sm8 sm9 sma smp sv1 sv10 sv2 sv3 sv3pt5 sv4 sv4pt5 ' +
    'sv5 sv6 sv6pt5 sv7 sv8 sv8pt5 sv9 sve svp swsh1 swsh10 swsh10tg swsh11 swsh11tg swsh12 swsh12pt5 ' +
    'swsh12pt5gg swsh12tg swsh2 swsh3 swsh35 swsh4 swsh45 swsh45sv swsh5 swsh6 swsh7 swsh8 swsh9 swsh9tg swshp tk1a ' +
    'tk1b tk2a tk2b xy0 xy1 xy10 xy11 xy12 xy2 xy3 xy4 xy5 xy6 xy7 xy8 xy9 ' +
    'xyp zsv10pt5';
  const STATIC_BOUNDS =
    '158 30 102 64 62 130 83 110 54 9 115 105 RC25+115 98 102 103 111 128 153 138 122 BW101/2 25 145_A ' +
    'SL11+95 34 18 130 124 132 106 100 146 SH3+103 DP56/2 21 165 H32+150 H32+150 109 117 114 93 111 100 101 108 100 ' +
    '100 97 102 116 111 108 107 5 RC32+83 132 132 123 95 90 102 HGSS25/2 12 12 12 12 12 12 12 12 ' +
    '25 15 188 130 295 124 122 120 141 27 111 75 66 113 40 88 SH6+130 RT6+114 SH9+150 AR9+SH12+99 17 17 17 17 ' +
    '17 17 17 17 17 173 16 18 172 234 258 69 271 169 169 78 124 173 146 183 78 236 196 SV94 ' +
    'SM248/2 258 244 279 230 207 266 245 218 226 99 175 250 180 190 16 500 216 216 TG30/2 217 TG30/2 215 160 ' +
    'GG70/2 TG30/2 209 201 80 203 73 SV122/3 183 233 237 284 186 TG30/2 SWSH307/3 10 10 12 12 39 146 125 116 113 ' +
    '109 113 122 164 110 100 164 123 XY211/2 172';
  const setNames = STATIC_SET_IDS.split(' ');
  const bounds = STATIC_BOUNDS.split(' ');
  const staticSets = new Map();
  let staticSize = 0;
  for (const [i, name] of setNames.entries()) {
    for (const token of bounds[i].split('+')) {
      const [, prefix, digits, tail = '', width = '0'] = /^([A-Z]*)(\d+)(_A)?(?:\/(\d))?$/.exec(token);
      const stem = name + '-' + prefix;
      staticSets.set(stem, {i:staticSets.size, stem, tail, width:+width, size:+digits, base:staticSize});
      staticSize += +digits;
    }
  }
  const ranges = Array.from(staticSets.values());

  // Interpolative coding. The midpoint must leave exactly enough slots
  // for both children. A forced subtree consumes no bits. Depth <= 18.
  function writeBic(w, values, start, count, lo, hi) {
    if (!count || hi - lo + 1 === count) return;
    const m = count >>> 1, value = values[start + m];
    writeIndex(w, value - lo - m, hi - lo - count + 2);
    writeBic(w, values, start, m, lo, value - 1);
    writeBic(w, values, start + m + 1, count - m - 1, value + 1, hi);
  }

  function readBic(d, out, count, lo, hi) {
    if (!count) return;
    if (hi - lo + 1 === count) {
      for (let i = lo; i <= hi; i++) out.push(i);
      return;
    }
    const m = count >>> 1;
    const value = lo + m + readIndex(d, hi - lo - count + 2);
    readBic(d, out, m, lo, value - 1);
    out.push(value);
    readBic(d, out, count - m - 1, value + 1, hi);
  }

  function bitCost(write) {
    const trial = new ArithmeticEncoder();
    write(trial);
    return trial.position + trial.pending;
  }

  function writeSelection(w, size, selected) {
    const k = selected.length;
    if (k === size) return;
    if (k === 1) return writeIndex(w, selected[0], size);
    const bic = t => writeBic(t, selected, 0, k, 0, size - 1);
    const subset = t => writeSubset(t, size, selected);
    const useBic = bitCost(bic) < bitCost(subset);
    w.bit(+useBic);
    if (useBic) bic(w);
    else subset(w);
  }

  function readSelection(d, size, k) {
    check(k >= 1 && k <= size, 'Invalid selection count');
    if (k === size || k === 1 || !d.bit()) return readSubset(d, size, k);
    const out = [];
    readBic(d, out, k, 0, size - 1);
    return out;
  }

  // Either describe the selected set names and their local subsets or
  // learn gaps across adjacent number ranges. Both use the same frozen
  // spelling rules. No card list, database or asset version is involved.
  function writeLocal(w, runs) {
    const indices = runs.map(run => run.spec.i);
    if (indices.length === 1) {
      const {spec, values} = runs[0];
      const prefix = values[0] === 0 && values[values.length - 1] === values.length - 1;
      w.bit(+prefix);
      if (prefix) {
        writeIndex(w, spec.i, ranges.length);
        writeIndex(w, values.length - 1, spec.size);
        return;
      }
    } else w.bit(0);
    const invert = indices.length > ranges.length / 2;
    w.bit(+invert);
    w.gamma(invert ? ranges.length - indices.length + 1 : indices.length);
    const adjacent = indices[indices.length - 1] - indices[0] === indices.length - 1;
    if (indices.length > 1 && indices.length < ranges.length) w.bit(+adjacent);
    if (adjacent) writeIndex(w, indices[0], ranges.length - indices.length + 1);
    else writeSelection(w, ranges.length, indices);
    const counts = new Numbers(), consecutive = new AdaptiveModel(2);
    for (const {spec, values} of runs) {
      const k = values.length;
      counts.write(w, k);
      if (k === spec.size) continue;
      if (k > 1) {
        const dense = values[k - 1] - values[0] === k - 1;
        consecutive.encode(w, +dense);
        if (dense) {
          writeIndex(w, values[0], spec.size - k + 1);
          continue;
        }
      }
      writeSelection(w, spec.size, values);
    }
  }

  function readLocal(d, add) {
    if (d.bit()) {
      const spec = ranges[readIndex(d, ranges.length)];
      const k = readIndex(d, spec.size) + 1;
      for (let j = 0; j < k; j++) add(spec, j);
      return;
    }
    const count = d.bit() ? ranges.length - d.gamma() + 1 : d.gamma();
    const counts = new Numbers(), consecutive = new AdaptiveModel(2);
    check(count > 0 && count <= ranges.length, 'Invalid range count');
    const adjacent = count === 1 || count === ranges.length || d.bit();
    const first = adjacent ? readIndex(d, ranges.length - count + 1) : 0;
    const indices = adjacent ? Array.from({length:count}, (_, i) => first + i) : readSelection(d, ranges.length, count);
    for (const i of indices) {
      const spec = ranges[i], k = counts.read(d);
      check(k <= spec.size, 'Too many collector numbers');
      if (k === spec.size || (k > 1 && consecutive.decode(d))) {
        const first = readIndex(d, spec.size - k + 1);
        for (let j = 0; j < k; j++) add(spec, first + j);
      } else for (const n of readSelection(d, spec.size, k)) add(spec, n);
    }
  }

  // Model the two most frequent strides and escape all other positive
  // gaps. Stable first-seen ties keep selection identical on both platforms.
  function writeStrides(w, values) {
    w.gamma(values.length);
    w.gamma(values[0] + 1);
    if (values.length === 1) return;
    const tail = values.slice(1).map(x => x - values[0] - 1);
    const size = staticSize - values[0] - 1;
    const subset = bitCost(t => writeSelection(t, size, tail)) < bitCost(t => writeGaps(t, values));
    w.bit(+subset);
    if (subset) writeSelection(w, size, tail);
    else writeGaps(w, values);
  }

  function writeGaps(w, values) {
    const gaps = values.slice(1).map((x, i) => x - values[i]);
    const frequencies = new Map();
    for (const gap of gaps) frequencies.set(gap, (frequencies.get(gap) || 0) + 1);
    let a = 0, b = 0;
    for (const [gap, n] of frequencies) {
      if (n > (frequencies.get(a) || 0)) { b = a; a = gap; }
      else if (n > (frequencies.get(b) || 0)) b = gap;
    }
    w.gamma(a);
    w.gamma(b ? 2 * Math.abs(b - a) + +(b < a) : 1);
    const model = Array.from({length:8}, () => new AdaptiveModel(3));
    let context = 0;
    for (const gap of gaps) {
      const symbol = gap === a ? 0 : gap === b ? 1 : 2;
      model[context].encode(w, symbol);
      if (symbol === 2) {
        w.bit(+(gap > a));
        w.gamma(Math.abs(gap - a));
      }
      context = (context * 2 + (symbol & 1)) & 7;
    }
  }

  function readStrides(d, add) {
    const count = d.gamma();
    let value = d.gamma() - 1, i = 0;
    check(count <= staticSize && value < staticSize, 'Invalid stride range');
    while (value >= ranges[i].base + ranges[i].size) i++;
    add(ranges[i], value - ranges[i].base);
    if (count === 1) return;
    if (d.bit()) {
      for (const offset of readSelection(d, staticSize - value - 1, count - 1)) {
        const n = value + 1 + offset;
        while (n >= ranges[i].base + ranges[i].size) i++;
        add(ranges[i], n - ranges[i].base);
      }
      return;
    }
    const a = d.gamma(), z = d.gamma();
    const b = z === 1 ? 0 : a + (z & 1 ? -1 : 1) * (z >>> 1);
    check(a <= staticSize && b >= 0 && b <= staticSize, 'Invalid stride');
    const model = Array.from({length:8}, () => new AdaptiveModel(3));
    let context = 0;
    for (let j = 1; j < count; j++) {
      const symbol = model[context].decode(d);
      const gap = symbol === 0 ? a : symbol === 1 ? b : a + (d.bit() ? 1 : -1) * d.gamma();
      value += gap;
      check(gap > 0 && value < staticSize, 'Invalid collector number');
      while (value >= ranges[i].base + ranges[i].size) i++;
      add(ranges[i], value - ranges[i].base);
      context = (context * 2 + (symbol & 1)) & 7;
    }
  }

  function writeStatic(w, known) {
    w.bit(+(known.size > 0));
    if (!known.size) return;
    const runs = ranges.filter(spec => known.has(spec)).map(spec =>
      ({spec, values:byNumber(known.get(spec), n => n)}));
    const values = runs.flatMap(({spec, values}) => values.map(n => spec.base + n));
    const strides = bitCost(t => writeStrides(t, values)) < bitCost(t => writeLocal(t, runs));
    w.bit(+strides);
    if (strides) writeStrides(w, values);
    else writeLocal(w, runs);
  }

  function readStatic(d, spend) {
    const ids = [];
    if (d.bit()) (d.bit() ? readStrides : readLocal)(d, (spec, n) => {
      const id = spec.stem + String(n + 1).padStart(spec.width, '0') + spec.tail;
      spend(id.length);
      ids.push(id);
    });
    return ids;
  }

  // Schema 7 vocabulary, frozen by value and order. These are text fragments,
  // never catalog positions. The literal table is always available.
  const setTokens = [...setNames, ...['base','bw','dp','ecard','ex','gym','hgss','mcd','me','neo','pl','pop',
    'sm','sv','swsh','xy','mtg','onepiece'].flatMap(stem =>
      ['','p',1,2,3,4,5,6,7,8,9,10,11,12].map(suffix => stem + suffix))
    .concat(['30th','30thc'], Array.from({length:12}, (_, i) => 'sv' + (i + 1) + 'pt5'),
      Array.from({length:12}, (_, i) => 'swsh' + (i + 1) + 'tg')).filter(name => !setNames.includes(name))];
  const affixTokens = ['BW','DP','GG','H','HGSS','RC','SH','SL','SM','SV','SWSH','TG','XY','-a','-b','-_A'];

  function writeNames(w, names, vocabulary, limit, spend) {
    check(names.length <= limit, 'Too many names');
    const indices = new Map(vocabulary.map((s, i) => [s, i]));
    const literal = [], known = [];
    for (const s of names) {
      if (indices.has(s)) { known.push(indices.get(s)); spend(s.length); }
      else literal.push(s);
    }
    w.gamma(known.length + 1);
    if (known.length) writeSubset(w, vocabulary.length, known.sort((a,b) => a-b));
    writeTable(w, literal, limit, spend, false, true);
  }

  function readNames(d, vocabulary, limit, spend) {
    const count = d.gamma() - 1;
    check(count <= limit, 'Too many names');
    const names = count ? readSubset(d, vocabulary.length, count).map(i => vocabulary[i]) : [];
    for (const s of names) spend(s.length);
    for (const s of readTable(d, limit - count, spend, false, true)) {
      check(!vocabulary.includes(s), 'Duplicate name encoding');
      names.push(s);
    }
    return orderedText(names);
  }

  // A separate adaptive bit-length model per numeric column. Learn small
  // repeated gaps as symbols. Larger mantissas cost exactly their bit width.
  class Numbers {
    constructor(learnGaps = false) {
      this.width = [];
      this.low = learnGaps ? [] : null;
    }
    write(w, n) {
      const width = 31 - Math.clz32(n);
      for (let i = 0; i <= width; i++) {
        (this.width[i] ??= new AdaptiveModel(2)).encode(w, +(i === width));
      }
      const rest = n - 2 ** width;
      if (this.low && width > 0 && width <= 7) {
        (this.low[width] ??= new AdaptiveModel(1 << width)).encode(w, rest);
      } else w.fixed(rest, width);
    }
    read(d) {
      let width = 0;
      while (!(this.width[width] ??= new AdaptiveModel(2)).decode(d)) {
        check(++width <= MAX_GAMMA_ZEROS, 'Number overflow');
      }
      const rest = this.low && width > 0 && width <= 7 ?
        (this.low[width] ??= new AdaptiveModel(1 << width)).decode(d) : d.fixed(width);
      return 2 ** width + rest;
    }
  }

  function runModels() {
    return { layout:new AdaptiveModel(2), count:new Numbers(), first:new Numbers(),
      consecutive:new AdaptiveModel(2), gaps:new Numbers(true) };
  }

  function writeNumbers(w, input, models) {
    const values = byNumber(input, x => x);
    const count = values.length;
    models.count.write(w, count);
    models.first.write(w, values[0] + 1);
    if (count === 1) return;
    const dense = values[count - 1] - values[0] === count - 1;
    models.consecutive.encode(w, +dense);
    if (dense) return;
    // On an unfamiliar set, a bounded span can beat warming up a gap
    // model. The endpoints are already determined by first and holes.
    if (count >= 8) {
      const span = values[count - 1] - values[0];
      const bounded = t => {
        t.gamma(span - count + 1);
        writeSelection(t, span - 1, values.slice(1, -1).map(n => n - values[0] - 1));
      };
      const useSpan = span <= MAX_SUBSET_ITEMS && bitCost(bounded) < bitCost(t => {
        const trial = new Numbers(true);
        for (let i = 1; i < count; i++) trial.write(t, values[i] - values[i - 1]);
      });
      w.bit(+useSpan);
      if (useSpan) return bounded(w);
    }
    for (let i = 1; i < count; i++) models.gaps.write(w, values[i] - values[i - 1]);
  }

  function readNumbers(d, remaining, models) {
    const count = models.count.read(d);
    check(count <= remaining, 'Too many transmitted identities');
    const values = [models.first.read(d) - 1];
    const dense = count > 1 && models.consecutive.decode(d);
    if (!dense && count >= 8 && d.bit()) {
      const span = d.gamma() + count - 1;
      check(span <= MAX_SUBSET_ITEMS && values[0] + span < MAX_INT, 'Invalid collector span');
      for (const n of readSelection(d, span - 1, count - 2)) values.push(values[0] + 1 + n);
      values.push(values[0] + span);
      return values;
    }
    while (values.length < count) {
      const n = values[values.length - 1] + (dense ? 1 : models.gaps.read(d));
      check(n < MAX_INT, 'Collector number overflow');
      values.push(n);
    }
    return values;
  }

  function encodeIdentitiesV7(w, ids) {
    check(ids.length <= MAX_IDENTITIES, 'Too many transmitted identities');
    const spend = identityBudget(), groups = new Map(), generic = [], affixes = new Set(), known = new Map();
    for (const id of ids) {
      const dash = id.lastIndexOf('-');
      const match = dash > 0 && /^([^0-9]*)([0-9]{1,10})([^0-9]*)$/.exec(id.slice(dash + 1));
      if (!match || Number(match[2]) >= MAX_INT) {
        generic.push(id);
        continue;
      }
      spend(canonicalUtf8(id, MAX_ID_BYTES).length);
      const set = id.slice(0, dash), [, prefix, digits, tail] = match;
      const affix = prefix + (tail ? '-' + tail : '');
      const width = digits.length > 1 && digits[0] === '0' ? digits.length : 0;
      // Key on the stem only. Combining the set and affix could alias
      // "cel25c--_A2" with "cel25c-2_A".
      const spec = staticSets.get(set + '-' + prefix);
      if (spec && tail === spec.tail && +digits > 0 && +digits <= spec.size && digits === String(+digits).padStart(spec.width, '0')) {
        if (!known.has(spec)) known.set(spec, []);
        known.get(spec).push(+digits - 1);
        continue;
      }
      if (affix) affixes.add(affix);
      if (!groups.has(set)) groups.set(set, new Map());
      const runs = groups.get(set);
      const key = affix + ':' + width;
      if (!runs.has(key)) runs.set(key, {affix, width, values: []});
      runs.get(key).values.push(Number(digits));
    }
    writeStatic(w, known);
    const sets = orderedText([...groups.keys()]);
    const names = orderedText([...affixes]);
    writeTable(w, generic, MAX_IDENTITIES, spend, false, true);
    w.bit(+(sets.length > 0));
    if (!sets.length) return;
    writeNames(w, sets, setTokens, MAX_SETS, spend);
    w.bit(+(names.length > 0));
    if (names.length) writeNames(w, names, affixTokens, MAX_PREFIXES, spend);
    names.unshift('');
    const indices = new Map(names.map((s, i) => [s, i]));
    const models = runModels();
    for (const set of sets) {
      const runs = [...groups.get(set).values()].sort((a, b) => indices.get(a.affix) - indices.get(b.affix) || a.width - b.width);
      check(runs.length <= MAX_RUNS_PER_SET, 'Too many numeric runs');
      const simple = runs.length === 1 && !runs[0].affix && !runs[0].width;
      models.layout.encode(w, +simple);
      if (!simple) w.gamma(runs.length);
      for (const run of runs) {
        if (!simple) {
          writeIndex(w, indices.get(run.affix), names.length);
          w.gamma(run.width + 1);
        }
        writeNumbers(w, run.values, models);
      }
    }
  }

  function decodeIdentitiesV7(d) {
    const spend = identityBudget();
    const ids = readStatic(d, spend);
    for (const id of readTable(d, MAX_IDENTITIES - ids.length, spend, false, true)) ids.push(id);
    const grouped = d.bit();
    const sets = grouped ? readNames(d, setTokens, Math.min(MAX_SETS, MAX_IDENTITIES - ids.length), spend) : [];
    check(!grouped || sets.length, 'Empty set table');
    const names = grouped && d.bit() ? readNames(d, affixTokens, MAX_PREFIXES, spend) : [];
    check(names.every(name => name && !/[0-9]|-.*-|-$/s.test(name)), 'Invalid collector affix');
    names.unshift('');
    const models = runModels();
    for (const set of sets) {
      const simple = models.layout.decode(d), runs = simple ? 1 : d.gamma();
      check(set && runs <= MAX_RUNS_PER_SET && runs <= MAX_IDENTITIES - ids.length, 'Invalid numeric runs');
      let previous = -1;
      for (let j = 0; j < runs; j++) {
        const index = simple ? 0 : readIndex(d, names.length), width = simple ? 0 : d.gamma() - 1;
        const key = index * (MAX_NUMERIC_DIGITS + 1) + width;
        check(key > previous && width !== 1 && width <= MAX_NUMERIC_DIGITS, 'Invalid number group');
        previous = key;
        const [head,tail = ''] = names[index].split('-');
        const prefix = set + '-' + head;
        const bytes = canonicalUtf8(prefix + tail, MAX_ID_BYTES).length;
        for (const n of readNumbers(d, MAX_IDENTITIES - ids.length, models)) {
          const digits = String(n);
          check(!width || digits.length < width, 'Invalid padding');
          const length = bytes + (width || digits.length);
          check(length <= MAX_ID_BYTES, 'Card ID too long');
          spend(length);
          ids.push(prefix + digits.padStart(width, '0') + tail);
        }
      }
    }
    const canonical = orderedText(ids);
    check(canonical.every((id, i) => /[^\p{Z}\t-\r\u001c-\u001f]/u.test(id) && (!i || canonical[i - 1] !== id)),
      'Blank or duplicate identity');
    return canonical;
  }

  function writePositions(w, total, positions) {
    w.gamma(positions.length);
    writeSubset(w, total, positions);
  }

  function writePalette(w, values, builtins, spend) {
    const frequencies = new Map();
    for (const value of values) frequencies.set(value, (frequencies.get(value) || 0) + 1);
    const custom = orderedText([...frequencies.keys()].filter(v => !builtins.includes(v)));
    const used = builtins.filter(v => frequencies.has(v)).concat(custom);
    // Stable ties prefer the built-in order, then unsigned UTF-8.
    const modal = used.reduce((a, b) => frequencies.get(a) >= frequencies.get(b) ? a : b);
    const all = used.length === 1;
    writeIndex(w, builtins.includes(modal) ? builtins.indexOf(modal) : builtins.length, builtins.length + 1);
    w.bit(+all);
    if (!all) for (const v of builtins) if (v !== modal) w.bit(+frequencies.has(v));
    if (!all || custom.length) writeTable(w, custom, values.length, spend);
    if (custom.includes(modal)) writeIndex(w, custom.indexOf(modal), custom.length);
    if (all) return;
    const others = used.filter(v => v !== modal);
    const indices = new Map(others.map((v, i) => [v, i]));
    const positions = [];
    values.forEach((v, i) => { if (v !== modal) positions.push(i); });
    writePositions(w, values.length, positions);
    for (const i of positions) writeIndex(w, indices.get(values[i]), others.length);
  }

  function readPalette(d, size, builtins, spend) {
    const symbol = readIndex(d, builtins.length + 1), all = d.bit();
    const isCustom = symbol === builtins.length;
    const others = all ? [] : builtins.filter((v, i) => i !== symbol && d.bit());
    const custom = !all || isCustom ? readTable(d, size, spend) : [];
    check(!custom.some(v => builtins.includes(v)) && (!isCustom || custom.length), 'Invalid custom palette');
    const modal = isCustom ? custom[readIndex(d, custom.length)] : builtins[symbol];
    for (const v of custom) if (v !== modal) others.push(v);
    check(all ? !others.length : others.length > 0 && others.length < size, 'Invalid palette size');
    const values = Array(size).fill(modal);
    if (!all) {
      const count = d.gamma();
      check(count < size, 'Missing modal value');
      for (const i of readSubset(d, size, count)) values[i] = others[readIndex(d, others.length)];
    }
    return values;
  }

  // Dense membership can repeat a pattern. Compare the actual arithmetic
  // bit counts with the subset code, including its population count.
  function writeBitmap(w, size, positions) {
    const model = Array.from({length:8}, () => new AdaptiveModel(2));
    let context = 0, j = 0;
    for (let i = 0; i < size; i++) {
      const bit = +(positions[j] === i);
      model[context].encode(w, bit);
      context = (context * 2 + bit) & 7;
      j += bit;
    }
  }

  function writeMembership(w, size, positions) {
    const k = positions.length;
    const subset = t => {
      const dense = 2 * (31 - Math.clz32(k)) + 1 > 32 - Math.clz32(size - 2);
      t.bit(+dense);
      if (dense) writeIndex(t, k - 1, size - 1);
      else t.gamma(k);
      writeSelection(t, size, positions);
    };
    const bitmap = size >= 16 && k * 8 >= size &&
      bitCost(t => writeBitmap(t, size, positions)) < bitCost(subset);
    if (size >= 16) w.bit(+bitmap);
    if (bitmap) writeBitmap(w, size, positions);
    else subset(w);
  }

  function readMembership(d, size) {
    check(size > 1, 'Invalid membership');
    if (size < 16 || !d.bit()) return readSelection(d, size, d.bit() ? readIndex(d, size - 1) + 1 : d.gamma());
    const model = Array.from({length:8}, () => new AdaptiveModel(2));
    const positions = [];
    let context = 0;
    for (let i = 0; i < size; i++) {
      const bit = model[context].decode(d);
      if (bit) positions.push(i);
      context = (context * 2 + bit) & 7;
    }
    check(positions.length * 8 >= size, 'Sparse bitmap');
    return positions;
  }

  // A selector column can predict each ID from the previous product and
  // collector number. Only the signed residual is sent. Noncanonical text,
  // repeated selectors on a row and unrelated games still use literal tags.
  function collectorNumber(id) {
    const suffix = id.slice(id.lastIndexOf('-') + 1);
    return /^[0-9]{1,9}$/.test(suffix) ? Number(suffix) : 0;
  }

  // Stable numeric order within each set improves prediction when e.g.
  // "-100" preceded "-11" in text order. Only the selector column moves.
  function productOrder(cardIds, indices) {
    const ordered = [];
    for (let start = 0; start < indices.length;) {
      const first = cardIds[indices[start]];
      const stem = first.slice(0, first.lastIndexOf('-') + 1);
      let end = start + 1;
      while (end < indices.length) {
        const id = cardIds[indices[end]];
        if (id.lastIndexOf('-') + 1 !== stem.length || !id.startsWith(stem)) break;
        end++;
      }
      const group = byNumber(indices.slice(start, end), i => collectorNumber(cardIds[i]));
      for (const i of group) ordered.push(i);
      start = end;
    }
    return ordered;
  }

  function writeProduct(w, value) {
    const large = value >= 1048576;
    w.bit(+large);
    if (large) w.fixed(Math.floor(value / 1048576), 20);
    w.fixed(value % 1048576, 20);
  }

  function readProduct(d) {
    const high = d.bit() ? d.fixed(20) : 0;
    const value = high * 1048576 + d.fixed(20);
    check(value > 0 && value <= 999999999999, 'Product ID overflow');
    return value;
  }

  function writeProducts(w, cardIds, indices, products) {
    const order = productOrder(cardIds, indices);
    writeProduct(w, products[order[0]]);
    if (order.length === 1) return;
    const offsets = order.map(i => products[i] - collectorNumber(cardIds[i]));
    const anchor = offsets.filter(n => n === offsets[0]).length > offsets.length / 2;
    w.bit(+anchor);
    const changes = [], deltas = [];
    for (let j = 1; j < order.length; j++) {
      const delta = offsets[j] - offsets[anchor ? 0 : j - 1];
      if (delta) { changes.push(j - 1); deltas.push(delta); }
    }
    w.gamma(changes.length + 1);
    if (changes.length) writeSelection(w, order.length - 1, changes);
    deltas.forEach((delta, j) => {
      const value = products[order[changes[j] + 1]];
      const z = delta > 0 ? 2 * delta - 2 : -2 * delta - 1;
      if (z < 2) w.fixed(z, 2);
      else if (z >= 1048576) {
        w.fixed(3, 2);
        writeProduct(w, value);
      } else {
        w.fixed(2, 2);
        const width = 31 - Math.clz32(z);
        writeIndex(w, width - 1, 19);
        w.fixed(z - 2 ** width, width);
      }
    });
  }

  function readProducts(d, cardIds, indices, rows) {
    const order = productOrder(cardIds, indices);
    const first = readProduct(d);
    rows[order[0]].push(PRODUCT + first);
    if (order.length === 1) return;
    const anchor = d.bit(), count = d.gamma() - 1;
    const changes = count ? readSelection(d, order.length - 1, count) : [];
    let previous = first - collectorNumber(cardIds[order[0]]), next = 0;
    for (let j = 1; j < order.length; j++) {
      const i = order[j], collector = collectorNumber(cardIds[i]);
      let n = previous + collector;
      if (changes[next] === j - 1) {
        next++;
        const kind = d.fixed(2);
        if (kind === 3) n = readProduct(d);
        else {
          let z = kind;
          if (kind === 2) {
            const width = readIndex(d, 19) + 1;
            z = 2 ** width + d.fixed(width);
          }
          n += z % 2 ? -(z + 1) / 2 : z / 2 + 1;
        }
      }
      check(n > 0 && n <= 999999999999, 'Product ID overflow');
      rows[i].push(PRODUCT + n);
      if (!anchor) previous = n - collector;
    }
  }

  const languages = tagTokens.filter(t => t.startsWith('variant:language:'));

  function disjoint(left, right) {
    let j = 0;
    for (const i of right) {
      while (left[j] < i) j++;
      if (left[j] === i) return false;
    }
    return true;
  }

  function writeTags(w, rows, spend) {
    const columns = new Map(), indices = [], products = [];
    rows.forEach((row, i) => {
      const numbers = row.variantTags.filter(t => PRODUCT_TAG.test(t));
      for (const tag of row.variantTags) {
        if (numbers.length === 1 && numbers[0] === tag) {
          indices.push(i);
          products[i] = Number(tag.slice(PRODUCT.length));
        } else {
          if (!columns.has(tag)) columns.set(tag, []);
          columns.get(tag).push(i);
        }
      }
    });
    w.bit(+(indices.length > 0));
    if (indices.length) {
      w.bit(+(indices.length === rows.length));
      if (indices.length < rows.length) writePositions(w, rows.length, indices);
      writeProducts(w, rows.map(r => r.cardId), indices, products);
    }
    const language = languages.find(tag => columns.get(tag)?.length === rows.length);
    const normal = columns.get(tagTokens[0]), holo = columns.get(tagTokens[1]);
    const pair = !!normal && !!holo && normal.length + holo.length === rows.length && disjoint(normal, holo);
    const common = !!language && ((!normal && !holo) || pair);
    w.bit(+common);
    if (common) {
      writeIndex(w, languages.indexOf(language), languages.length);
      columns.delete(language);
      w.bit(+pair);
      if (pair) {
        writeMembership(w, rows.length, holo);
        columns.delete(tagTokens[0]);
        columns.delete(tagTokens[1]);
      }
    }
    const other = orderedText([...columns.keys()]);
    writeTable(w, other, MAX_TOTAL_TAGS - indices.length, spend, true);
    let previous = [];
    for (const tag of other) {
      const positions = columns.get(tag);
      const all = positions.length === rows.length;
      w.bit(+all);
      if (!all) {
        let complement = false;
        if (previous.length && previous.length < rows.length) {
          complement = previous.length + positions.length === rows.length && disjoint(previous, positions);
          w.bit(+complement);
        }
        if (!complement) writeMembership(w, rows.length, positions);
      }
      previous = positions;
    }
  }

  function readTags(d, cardIds, spend) {
    const size = cardIds.length, rows = Array.from({length:size}, () => []);
    let total = 0;
    if (d.bit()) {
      const all = d.bit();
      total = all ? size : d.gamma();
      check(total <= size && total <= MAX_TOTAL_TAGS, 'Too many products');
      const positions = all ? Array.from({length:size}, (_, i) => i) : readSubset(d, size, total);
      readProducts(d, cardIds, positions, rows);
    }
    const implicit = new Set();
    if (d.bit()) {
      const language = languages[readIndex(d, languages.length)];
      const pair = d.bit();
      total += size * (pair ? 2 : 1);
      check(total <= MAX_TOTAL_TAGS, 'Too many variant tags');
      implicit.add(language);
      const holo = pair ? readMembership(d, size) : [];
      if (pair) {
        check(holo.length < size, 'Missing normal type');
        implicit.add(tagTokens[0]);
        implicit.add(tagTokens[1]);
      }
      let j = 0;
      rows.forEach((row, i) => {
        row.push(language);
        if (pair) {
          row.push(tagTokens[holo[j] === i ? 1 : 0]);
          if (holo[j] === i) j++;
        }
      });
    }
    const tags = readTable(d, MAX_TOTAL_TAGS - total, spend, true);
    let previous = [];
    for (const tag of tags) {
      check(!implicit.has(tag), 'Duplicate common tag');
      const all = d.bit(), complement = !all && previous.length && d.bit();
      let positions = [];
      if (complement) {
        let j = 0;
        for (let i = 0; i < size; i++) {
          if (previous[j] === i) j++;
          else positions.push(i);
        }
      } else if (!all) positions = readMembership(d, size);
      const length = all ? size : positions.length;
      total += length;
      check((all || length < size) && total <= MAX_TOTAL_TAGS, 'Too many variant tags');
      for (let i = 0; i < length; i++) {
        const row = rows[all ? i : positions[i]];
        check(row.length < MAX_TAGS_PER_ROW && row[0] !== tag, 'Too many or duplicate tags');
        row.push(tag);
      }
      previous = positions;
    }
    return rows;
  }

  function encodePhysicalRowsV7(w, counts, rows) {
    const size = rows.length;
    if (!size) return;
    const spend = identityBudget();
    function positions(values, predicate) {
      const indices = [];
      values.forEach((v, i) => { if (predicate(v)) indices.push(i); });
      return indices;
    }
    const plain = counts.length === size && rows.every(r => r.quantity === 1 && r.printingType === 'Standard' &&
      !r.isFirstEdition && !r.isGraded && r.rawCondition === 'NM' && !r.variantTags.length);
    w.bit(+plain);
    if (plain) return;
    const printing = PRINTINGS_V7.indexOf(rows[0].printingType);
    const uniform = counts.length === size && printing >= 0 && rows.every(r =>
      r.quantity === 1 && r.printingType === rows[0].printingType &&
      !r.isFirstEdition && !r.isGraded && r.rawCondition === 'NM');
    w.bit(+uniform);
    if (uniform) {
      writeIndex(w, printing, PRINTINGS_V7.length);
      writeTags(w, rows, spend);
      return;
    }
    const multiple = positions(counts, n => n > 1);
    w.bit(+!multiple.length);
    if (multiple.length) {
      writePositions(w, counts.length, multiple);
      for (const i of multiple) w.gamma(counts[i] - 1);
    }
    const copies = positions(rows, row => row.quantity > 1);
    w.bit(+!copies.length);
    if (copies.length) {
      writePositions(w, size, copies);
      for (const i of copies) w.gamma(rows[i].quantity - 1);
    }
    writePalette(w, rows.map(row => row.printingType), PRINTINGS_V7, spend);
    const first = positions(rows, row => row.isFirstEdition);
    w.bit(first.length ? 1 : 0);
    if (first.length) {
      w.bit(+(first.length === size));
      if (first.length < size) writePositions(w, size, first);
    }
    const graded = positions(rows, row => row.isGraded);
    w.bit(graded.length ? 1 : 0);
    if (graded.length) {
      writePositions(w, size, graded);
      for (const i of graded) writeIndex(w, (rows[i].gradeScoreTenths ?? -1) + 1, 102);
    }
    writePalette(w, rows.map(row => row.rawCondition), CONDITION_VALUES, spend);
    writeTags(w, rows, spend);
  }

  function decodePhysicalRowsV7(d, ids) {
    if (!ids.length) return [];
    const spend = identityBudget();
    if (d.bit()) return ids.map(cardId => ({cardId, quantity:1, printingType:'Standard', isFirstEdition:false,
      isGraded:false, gradeScoreTenths:null, rawCondition:'NM', variantTags:[]}));
    if (d.bit()) {
      const printingType = PRINTINGS_V7[readIndex(d, PRINTINGS_V7.length)];
      const tags = readTags(d, ids, spend), spendText = rowTextBudget();
      return ids.map((cardId, i) => {
        const row = {cardId, quantity:1, printingType, isFirstEdition:false, isGraded:false,
          gradeScoreTenths:null, rawCondition:'NM', variantTags:tags[i].sort(compareUtf8)};
        spendText(row);
        return row;
      });
    }
    const counts = Array(ids.length).fill(1);
    let size = ids.length;
    if (!d.bit()) for (const i of readSubset(d, ids.length, d.gamma())) {
      const extra = d.gamma();
      size += extra;
      check(size <= MAX_PHYSICAL_ROWS, 'Too many physical rows');
      counts[i] += extra;
    }
    const quantities = Array(size).fill(1);
    if (!d.bit()) for (const i of readSubset(d, size, d.gamma())) {
      quantities[i] = d.gamma() + 1;
      check(quantities[i] <= MAX_INT, 'Quantity overflow');
    }
    const printing = readPalette(d, size, PRINTINGS_V7, spend);
    const first = Array(size).fill(false), graded = Array(size).fill(false), grades = Array(size).fill(null);
    if (d.bit()) {
      if (d.bit()) first.fill(true);
      else for (const i of readSubset(d, size, d.gamma())) first[i] = true;
    }
    if (d.bit()) for (const i of readSubset(d, size, d.gamma())) {
      graded[i] = true;
      const score = readIndex(d, 102);
      if (score) grades[i] = score - 1;
    }
    const conditions = readPalette(d, size, CONDITION_VALUES, spend);
    const tags = readTags(d, ids.flatMap((id, i) => Array(counts[i]).fill(id)), spend);
    const spendText = rowTextBudget();
    const rows = [];
    ids.forEach((cardId, j) => {
      for (let n = 0; n < counts[j]; n++) {
        const i = rows.length;
        const row = {cardId, quantity:quantities[i], printingType:printing[i], isFirstEdition:first[i],
          isGraded:graded[i], gradeScoreTenths:grades[i], rawCondition:conditions[i], variantTags:tags[i]};
        spendText(row);
        row.variantTags.sort(compareUtf8);
        check(!n || comparePhysical(rows[i - 1], row) < 0, 'Noncanonical physical rows');
        rows.push(row);
      }
    });
    return rows;
  }

  function requireSchema(version) {
    check(version === 6 || version === CURRENT_SCHEMA_VERSION,
      'Unsupported share schema version ' + version + '. Update Miror to open this Sigil.');
  }


  const AdaptiveIdentityCodec = {
    CURRENT_SCHEMA_VERSION,
    encode(manifest, extensions = manifest.extensions ?? [], link = false) {
      const { metadata = {}, entries } = manifest;
      const { catalogAssetVersion = 0 } = metadata;
      const schemaVersion = metadata.schemaVersion === undefined ? CURRENT_SCHEMA_VERSION : metadata.schemaVersion;
      requireSchema(schemaVersion);
      check(Array.isArray(extensions) && extensions.length <= MAX_EXTENSIONS, 'Invalid share extension count');
      const asset = uleb(catalogAssetVersion);
      // #1 HHHH0ESD. For schema 7 the high nibble is the start of
      // the arithmetic stream. Schema 6 has its inline asset number here.
      const packed = link && schemaVersion === 7;
      const flags = (extensions.length ? 4 : 0) | (packed ? 2 : Math.min(catalogAssetVersion, 15) << 4);
      const header = link ? [flags, ...(!packed && catalogAssetVersion >= 15 ? asset : [])] :
        [77, 83, 1, 1, schemaVersion, ...asset];
      const byId = new Map();
      for (const row of normalizeRows(entries)) {
        if (!byId.has(row.cardId)) byId.set(row.cardId, []);
        byId.get(row.cardId).push(row);
      }
      const writer = new ArithmeticEncoder();
      const ids = [...byId.keys()];
      if (schemaVersion === 6) {
        const variants = encodeIdentities(writer, ids).map(id => byId.get(id));
        encodePhysicalRows(writer, variants.map(rows => rows.length), variants.flat());
      } else {
        if (packed) {
          writer.fixed(0, 4);
          writer.bit(+(catalogAssetVersion !== 0));
          if (catalogAssetVersion !== 0) {
            writer.bit(+(catalogAssetVersion !== 14));
            if (catalogAssetVersion !== 14) for (const byte of asset) writer.fixed(byte, 8);
          }
        }
        encodeIdentitiesV7(writer, ids);
        const variants = [...byId.values()];
        encodePhysicalRowsV7(writer, variants.map(rows => rows.length), variants.flat());
      }
      let core = writer.finish(schemaVersion === 7);
      if (packed) {
        header[0] |= core[0] << 4;
        core = core.subarray(1);
      }
      const chunks = link && !extensions.length ? [header, core] : [header, uleb(core.length), core, uleb(extensions.length)];
      let previous = 0;
      let total = 0;
      for (const { id, payload } of extensions) {
        check(id > previous, 'Extension IDs must be positive, unique and ascending');
        previous = id;
        check(payload.length <= MAX_EXTENSION_BYTES, 'Share extension is too large');
        total += payload.length;
        check(total <= MAX_TOTAL_EXTENSION_BYTES, 'Share extensions are too large');
        check(payload instanceof Uint8Array || (Array.isArray(payload) &&
          payload.every(b => Number.isInteger(b) && b >= 0 && b <= 255)), 'Invalid share extension payload');
        chunks.push(uleb(id), uleb(payload.length), payload);
      }
      const length = chunks.reduce((sum, chunk) => sum + chunk.length, 0);
      check(length <= MAX_ENVELOPE_BYTES, TOO_LARGE);
      const bytes = new Uint8Array(length);
      let offset = 0;
      for (const chunk of chunks) {
        bytes.set(chunk, offset);
        offset += chunk.length;
      }
      return bytes;
    },

    decode(bytes, flags = null) {
      check(bytes.length <= MAX_ENVELOPE_BYTES, TOO_LARGE);
      const cursor = new EnvelopeReader(bytes);
      let schemaVersion, catalogAssetVersion;
      if (flags === null) {
        check(isMS(cursor.read(2)), 'Unknown share payload magic');
        const version = cursor.read(1)[0];
        check(version === 1, 'Unsupported adaptive identity version ' + version);
        const type = cursor.read(1)[0];
        check(type === 1, 'Unsupported adaptive share type ' + type);
        schemaVersion = cursor.uleb();
        // MS v1 schemas 0 through 6 share the original arithmetic core.
        if (schemaVersion > 6) requireSchema(schemaVersion);
        catalogAssetVersion = cursor.uleb();
      } else if (flags & 2) {
        schemaVersion = 7;
      } else {
        schemaVersion = 6;
        catalogAssetVersion = flags >>> 4;
        if (catalogAssetVersion === 15) {
          catalogAssetVersion = cursor.uleb();
          check(catalogAssetVersion >= 15, 'Noncanonical asset version');
        }
      }
      const packed = flags !== null && schemaVersion === 7;
      const delimited = flags === null || (flags & 4);
      const coreSize = delimited ? cursor.uleb() : bytes.length - cursor.position;
      check(coreSize > 0, INCOMPLETE);
      check(coreSize + Number(packed) <= MAX_CORE_BYTES, 'Invalid core length');
      let core = cursor.read(coreSize);
      if (packed) {
        const joined = new Uint8Array(coreSize + 1);
        joined[0] = flags >>> 4;
        joined.set(core, 1);
        core = joined;
      }

      const count = delimited ? cursor.uleb() : 0;
      check(flags === null || !delimited || count, INCOMPLETE);
      check(count <= MAX_EXTENSIONS, 'Too many share extensions');
      const extensions = [];
      let previous = 0;
      let total = 0;
      for (let i = 0; i < count; i++) {
        const id = cursor.uleb();
        check(id > previous, 'Extension IDs must be positive and strictly ascending');
        previous = id;
        const size = cursor.uleb();
        total += size;
        check(size <= MAX_EXTENSION_BYTES && total <= MAX_TOTAL_EXTENSION_BYTES, 'Share extension is too large');
        extensions.push({ id, payload: new Uint8Array(cursor.read(size)) });
      }
      check(cursor.position === bytes.length, 'Trailing bytes after share payload');

      const decoder = new ArithmeticDecoder(core, packed ? 4 : 0);
      if (packed) {
        if (!decoder.bit()) catalogAssetVersion = 0;
        else if (!decoder.bit()) catalogAssetVersion = 14;
        else {
          catalogAssetVersion = readUleb(() => decoder.fixed(8));
          check(catalogAssetVersion !== 0 && catalogAssetVersion !== 14, 'Noncanonical asset version');
        }
      }
      const metadata = {schemaVersion, catalogAssetVersion};
      const entries = schemaVersion <= 6 ? decodePhysicalRows(decoder, decodeIdentities(decoder)) :
        decodePhysicalRowsV7(decoder, decodeIdentitiesV7(decoder));
      decoder.requireFinished(schemaVersion === 7);
      const manifest = { metadata, encodingMode: 'IDENTITY_ARITH_V1', entries };
      if (extensions.length) manifest.extensions = extensions;
      return manifest;
    }
  };

  const ShareManifestBinaryCodec = {
    encode(manifest) {
      return AdaptiveIdentityCodec.encode(manifest);
    },

    decode(bytes) {
      check(bytes.length <= MAX_ENVELOPE_BYTES, TOO_LARGE);
      if (isMRSH(bytes) && (bytes[4] === 1 || bytes[4] === 2)) {
        throw new Error('Retired MRSH format version ' + bytes[4] + '. Ask for a new Sigil.');
      }
      check(isMS(bytes), 'Unknown share payload magic');
      return AdaptiveIdentityCodec.decode(bytes);
    }
  };

  async function decodeManifestPayload(bytes) {
    check(bytes.length, INCOMPLETE);
    const flags = bytes[0];
    if (!(flags & 8)) {
      const body = bytes.subarray(1);
      return AdaptiveIdentityCodec.decode(flags & 1 ? await decompress(body, true) : body, flags);
    }
    // A verified legacy Sigil can be rewrapped byte-for-byte in Base62.
    return ShareManifestBinaryCodec.decode(isMS(bytes) || isMRSH(bytes) ? bytes : await decompress(bytes));
  }

  async function encodeShare(manifest) {
    const raw = AdaptiveIdentityCodec.encode(manifest, undefined, true);
    let bytes = raw;
    const compressed = fixedDeflate(raw.subarray(1));
    if (compressed.length + 1 < raw.length) {
      bytes = new Uint8Array(compressed.length + 1);
      bytes[0] = raw[0] | 1;
      bytes.set(compressed, 1);
    }
    return {bytes, ...shareCodes(bytes)};
  }

  // encodeShare pins a schema. For automatic selection a dictionary or
  // transport limit may rule out just one candidate. Equal byte counts favor v6.
  async function encodeBestShare(manifest) {
    const {metadata = {}} = manifest;
    if (metadata.schemaVersion !== undefined) requireSchema(metadata.schemaVersion);
    const [legacy, current] = await Promise.allSettled([6, CURRENT_SCHEMA_VERSION].map(async schemaVersion => {
      const encoded = await encodeShare({...manifest, metadata:{...metadata, schemaVersion}});
      return {...encoded, schemaVersion};
    }));
    if (legacy.status === 'fulfilled' && (current.status === 'rejected' ||
        legacy.value.bytes.length <= current.value.bytes.length)) return legacy.value;
    if (current.status === 'rejected') throw current.reason;
    return current.value;
  }

  async function decodeShare(input) {
    // Session tabs store the bare fragment. Do not treat ordinary numbers
    // in pasted prose as links.
    const text = validInput(input) ? stripFormats(input).trim() : '';
    // Explicit import can explain a damaged bare fragment. Automatic
    // clipboard detection still requires a verified CRC for hashtags.
    const bare = text.startsWith('#1') ? text.slice(1) : text;
    const candidate = resolveCandidate(findCandidate(input)) ??
      (bare.startsWith('1') ? {code:compactCode(bare)} : null);
    if (!candidate && uriCode(text) === '1') throw new Error(INCOMPLETE);
    check(candidate, 'Paste a Miror share link or legacy Sigil code.');
    const {code} = candidate;
    const bytes = candidate.bytes ?? decodeTransport(code);
    const manifest = await decodeManifestPayload(bytes);
    return { ...manifest, bytes, ...shareCodes(bytes, code) };
  }

  function sameResolution(a, b) {
    // Equal prices alone do not identify a product. Compare the selected
    // market rows, including their stamps, foils, IDs and price keys.
    function sameQuote(x, y) {
      return x === y || (x?.price === y?.price && x?.exact === y?.exact && x?.estimate === y?.estimate &&
        x?.tags?.length === y?.tags?.length &&
        (!x?.tags || x.tags.every((tag, i) => tag === y.tags[i])));
    }
    return a.first === b.first && a.lang === b.lang && sameQuote(a.usd, b.usd) && sameQuote(a.eur, b.eur) &&
      sameQuote(a.catalogUsd, b.catalogUsd) && sameQuote(a.catalogEur, b.catalogEur) &&
      a.app.length === b.app.length && a.app.every((quote, i) => sameQuote(quote, b.app[i]));
  }

  // Work on the flat rows returned by decodeShare. Do not rewrite arbitrary
  // user text, packed tags, custom printings or conflicting language/type tags.
  function compactEntry(entry, resolve) {
    const tags = entry.variantTags || [];
    if (!tags.length || tags.some(t => t.includes(','))) return entry;
    const lower = tags.map(t => t.toLowerCase());
    const original = resolve?.(entry);
    const details = original?.details || [];
    const has = tag => details.some(q => q.tags.includes(tag));
    const english = !lower.some(t => t.startsWith('variant:language:') && t !== 'variant:language:en');
    const types = lower.filter(t => t.startsWith('variant:type:'));
    const type = types.length === 1 && types[0].slice('variant:type:'.length);
    const printing = entry.printingType ?? 'Standard';
    const normal = /^standard$/i.test(printing) ? 'normal' : /^holo$/i.test(printing) ? 'holo' :
      /^(?:rev|reverse) holo$/i.test(printing) ? 'reverse' : null;
    // Printing is a physical field. A conflicting type is independent evidence.
    const dropType = details.length > 0 && type === normal;

    // Try dropping related hints together first. Removing just one of a
    // shared product and its type can change which printing the app selects.
    const TYPE = 1, KEY = 2, STAMP = 4, PRODUCT = 8;
    const groups = lower.map(tag => {
      if (dropType && tag === types[0]) return TYPE;
      if (!details.length) return 0;
      if (tag.startsWith('variant:pricekey:') && has(tag)) return KEY;
      if (tag.startsWith('variant:product:') && !original.ambiguous && has(tag)) return PRODUCT;
      if (tag === 'variant:stamp:30th-anniversary' &&
          original.variants.every(q => q.tags.includes(tag))) return STAMP;
      return 0;
    });
    const mask = groups.reduce((bits, group) => bits | group, 0);
    let best = entry, saved = 0;
    for (let bits = mask; ; bits = (bits - 1) & mask) {
      let size = 0;
      const variantTags = tags.filter((tag, i) => {
        if (!(groups[i] & bits) && !(english && lower[i] === 'variant:language:en')) return true;
        size += tag.length;
        return false;
      });
      if (size > saved) {
        const candidate = {...entry, variantTags};
        if (!resolve || sameResolution(original, resolve(candidate))) {
          best = candidate;
          saved = size;
          if (bits === mask) break;
        }
      }
      if (!bits) break;
    }
    return best;
  }

  function compactShareEntries(entries, resolve) {
    const result = entries.map(entry => compactEntry(entry, resolve));
    // The wire encoder combines equal physical rows. That would lose a
    // separate tile, CSV row and app stack. Revert the affected card only.
    const seen = new Set(), collisions = new Set();
    for (const row of result) {
      const key = JSON.stringify([row.cardId, row.printingType ?? 'Standard', !!row.isFirstEdition,
        !!row.isGraded, row.gradeScoreTenths, row.rawCondition === undefined ? 'NM' : row.rawCondition,
        [...new Set(row.variantTags)].sort(compareUtf8)]);
      if (seen.has(key)) collisions.add(row.cardId);
      seen.add(key);
    }
    if (collisions.size) {
      result.forEach((row, i) => { if (collisions.has(row.cardId)) result[i] = entries[i]; });
    }
    return result;
  }

  // Unknown extensions may refer to the original row order. Earlier MS v1
  // schemas without extensions can safely migrate to the shortest writer.
  function canCompact({metadata, extensions}) {
    const version = metadata.schemaVersion;
    return !extensions?.length && Number.isInteger(version) && version >= 0 && version <= CURRENT_SCHEMA_VERSION;
  }

  function compactShareManifest({metadata, encodingMode, entries, extensions}, resolve) {
    if (!canCompact({metadata, extensions})) {
      return {metadata, encodingMode, entries, extensions};
    }
    return {metadata:{...metadata, schemaVersion:CURRENT_SCHEMA_VERSION}, encodingMode,
      entries:compactShareEntries(entries, resolve)};
  }

  // Use the source order to recheck the last winner when a later snapshot
  // arrives. An older, shorter code can cease to be safe (e.g. a new product).
  const verifiedRows = new WeakMap();
  function stillEquivalent(previous, decoded, lean, resolve) {
    const prior = verifiedRows.get(previous);
    return prior?.source === decoded && prior.rows.every((row, i) => {
      const original = decoded.entries[i], allowed = lean.entries[i];
      return row.printingType === original.printingType &&
        allowed.variantTags.every(tag => row.variantTags.includes(tag)) &&
        (!resolve || sameResolution(resolve(original), resolve(row)));
    });
  }

  // Retain each source index across the canonical sort. Check the actual
  // transport round trip, including quantities and all condition fields,
  // against the exact pruning decisions approved for those source rows.
  async function compactShare(decoded, resolve, previous = decoded) {
    if (!canCompact(decoded)) return decoded;
    const lean = compactShareManifest(decoded, resolve);
    const best = stillEquivalent(previous, decoded, lean, resolve) ? previous : decoded;
    if (best !== decoded && verifiedRows.get(best).rows.every((row, i) => !comparePhysical(row, lean.entries[i]))) {
      return best;
    }
    const compact = await verifiedCandidate(decoded, resolve, best, lean);
    // Two complementary type columns can cost less than one partial
    // column plus exceptions. Try retaining the original types as well.
    // Never infer a tag, or remove a selector beyond the verified projection.
    if (!resolve) return compact;
    let restored = false;
    const entries = lean.entries.map((row, i) => {
      const source = decoded.entries[i];
      if (row === source) return row;
      const retained = new Set(row.variantTags);
      const variantTags = source.variantTags.filter(t => retained.has(t) || /^variant:type:/i.test(t));
      if (variantTags.length === row.variantTags.length) return row;
      const candidate = {...row, variantTags};
      if (!sameResolution(resolve(source), resolve(candidate))) return row;
      restored = true;
      return candidate;
    });
    if (!restored) return compact;
    try {
      return await verifiedCandidate(decoded, resolve, compact, {...lean, entries});
    } catch {
      // Extra tags may exceed a budget even when the lean frame fits.
      return compact;
    }
  }

  async function verifiedCandidate(decoded, resolve, best, lean) {
    const encoded = await encodeBestShare(lean);
    const tied = encoded.shareCode.length === best.shareCode.length;
    if (encoded.shareCode.length > best.shareCode.length ||
        (tied && (encoded.schemaVersion !== 6 || best.metadata.schemaVersion === 6))) return best;
    const checked = await decodeShare(encoded.shareCode);
    if (checked.metadata.schemaVersion !== encoded.schemaVersion ||
        checked.metadata.catalogAssetVersion !== decoded.metadata.catalogAssetVersion ||
        checked.entries.length !== decoded.entries.length) return best;
    const sorted = ordered(lean.entries.map((row, index) => ({row, index})),
      (a, b) => comparePhysical(a.row, b.row), item => rowKey(item.row));
    const rows = [];
    for (let i = 0; i < sorted.length; i++) {
      const {row, index} = sorted[i];
      const source = decoded.entries[index];
      const actual = checked.entries[i];
      if (actual.quantity !== source.quantity || comparePhysical(actual, row) ||
          (resolve && !sameResolution(resolve(source), resolve(actual)))) return best;
      rows[index] = actual;
    }
    verifiedRows.set(checked, {source:decoded, rows});
    return checked;
  }

  const api = {
    CURRENT_SCHEMA_VERSION, compactShareManifest, compactShareEntries, compactShare,
    encodeShare, encodeBestShare, compress, ArithmeticEncoder, encodeIdentities, encodePhysicalRows,
    decodeShare, extractMirorCodeFromInput, extractMirorCodeFromDeepLinkUri,
    isMirorShareLinkOrCode, toCompatibleCode, toShareCode, formatMirorShareLink, decompress,
    BaseNCodec, Base62Codec, AsciiCodeCodec, SigilCodeCodec, SafeCodeCodec, ShareManifestBinaryCodec, AdaptiveIdentityCodec,
    PRACTICAL_V1_SYMBOLS, MAX_ENVELOPE_BYTES
  };
  if (isNode) module.exports = api;
  else globalThis.MirorSigil = api;
})();
