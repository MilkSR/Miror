// Miror Sigil wire format. No catalog or network access is needed to decode a collection.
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
  const MAX_PHYSICAL_ROWS = 65_535;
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

  const symbols = PRACTICAL_V1_SYMBOLS;
  const digitIndex = new Map(Array.from(symbols, (s, i) => [s, i]));
  const radix = symbols.length;
  const groupRadix = BigInt(radix) ** 4n;
  const hexByte = Array.from({ length: 256 }, (_, n) => n.toString(16).padStart(2, '0'));

  // Process four base-2028 digits per BigInt operation. A group fits exactly
  // in a Number (2028^4 < 2^44). Leading zero bytes are counted separately.
  const BaseNCodec = {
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
          for (let i = 0; i < 4 && (padded || group); i++) {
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
        const digit = digitIndex.get(body[i]);
        check(digit !== undefined, 'Unknown Sigil symbol at offset ' + i);
        group = group * radix + digit;
        if ((body.length - i - 1) % 4 === 0) {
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

  function crc32(bytes) {
    let crc = -1;
    for (const byte of bytes) {
      crc ^= byte;
      for (let bit = 0; bit < 8; bit++) crc = (crc >>> 1) ^ (-(crc & 1) & 0xedb88320);
    }
    return ~crc >>> 0;
  }

  function verifyChecksum(payload) {
    check(payload.length >= 4, 'Code payload is too short');
    const bytes = payload.subarray(0, -4);
    const view = new DataView(payload.buffer, payload.byteOffset, payload.byteLength);
    check(crc32(bytes) === view.getUint32(bytes.length, true), 'Code checksum failed');
    return bytes;
  }

  function withChecksum(bytes) {
    const payload = new Uint8Array(bytes.length + 4);
    payload.set(bytes);
    new DataView(payload.buffer).setUint32(bytes.length, crc32(bytes), true);
    return payload;
  }

  function brandedCode(bytes) {
    check(bytes.length <= MAX_COMPAT_CHARS, 'Sigil Code is too long');
    return 'Miror:' + BaseNCodec.encode(withChecksum(bytes));
  }

  const SigilCodeCodec = {
    encode(bytes) {
      const code = brandedCode(bytes);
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
  const prefixes = ['Miror:', 'M:', 'MIROR-SIGIL:', COMPAT_PREFIX];
  const authority = /^(https?:\/\/(?:www\.)?miror\.dog|miror:\/\/(?:s|sigil))(?=[/?#]|$)/i;
  const rawStart = /(?:^|[(:<\[{"'“‘\x60])(?=(?:Miror|M|MIROR-SIGIL|MIROR-COMPAT-1)(?::|%3[Aa]))/;
  const whitespace = /[\p{Z}\t-\r\u001c-\u001f]/u;
  const percentDecoder = new TextDecoder('utf-8', { ignoreBOM: true });

  function decodePercentRuns(input) {
    // Decode each contiguous byte sequence once, leaving + and malformed escapes intact.
    return input.replace(/(?:%[0-9a-f]{2})+/gi, run => {
      const bytes = new Uint8Array(run.length / 3);
      for (let i = 0; i < bytes.length; i++) {
        bytes[i] = parseInt(run.slice(i * 3 + 1, i * 3 + 3), 16);
      }
      return percentDecoder.decode(bytes);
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
    return candidate(path) || wrapped;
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
  const MAX_WRAP_LOOKAHEAD = MAX_SIGIL_CHARS * 10;
  const tokens = /[^\s\p{Z}]+/gu;

  function compactCode(text) {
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

  const validInput = input => typeof input === 'string' && input.length <= 1024 * 1024;

  function extractMirorCodeFromDeepLinkUri(uri) {
    if (!validInput(uri)) return null;
    const start = uriCode(uri);
    const code = start && compactCode(start);
    return code && hasPayload(code) ? code : null;
  }

  // Only pasted URLs can continue across whitespace. Platform callbacks still
  // require one complete URI. Decode the first payload token just once.
  function pastedUrlCandidate(initial, input, start, end = input.length) {
    let tail = input.slice(start, Math.min(start + MAX_WRAP_LOOKAHEAD, end)).trimEnd();
    if (!hasPayload(initial)) {
      const first = tail.matchAll(tokens).next().value;
      if (!first) return null;
      initial += decodePercentRuns(first[0]);
      tail = tail.slice(first.index + first[0].length);
    }
    const code = compactCode(initial);
    if (!hasPayload(code)) return null;
    return {code, tail: initial === code ? tail : ''};
  }

  // A word of ordinary chat may also be valid Base64URL or Sigil runes.
  // Prefer an intact checksum, then try a bounded number of wrap points.
  function resolveCandidate(candidate) {
    if (!candidate?.tail) return candidate;
    const {code, tail} = candidate;
    const compatible = code.startsWith(COMPAT_PREFIX);
    const codec = compatible ? SafeCodeCodec : SigilCodeCodec;
    function verify(text) {
      try {
        return {code:text, bytes:codec.decode(text)};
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
          (compatible ? BASE64URL.includes(decoded[length]) : digitIndex.has(decoded[length]))) length++;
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
      const result = verify(joined.slice(0, end));
      if (result) return result;
    }
    return {code:explicitWrap ? joined : code};
  }

  function findCandidate(input) {
    if (!validInput(input)) return null;
    // A bare prefix can label a complete share link later in the message.
    let fallback = null, wrappedUrl = false, tailStart = 0, tailEnd = input.length;
    for (const token of input.matchAll(tokens)) {
      const text = token[0];
      if (text.includes('://')) {
        // An unrelated URI cannot expose a raw code or continue an earlier one.
        tailEnd = Math.min(tailEnd, token.index);
        const start = uriCode(text.replace(/^[(<\[{"'“‘\x60]*/, '').replace(/^Code:/, ''));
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
    return resolveCandidate(findCandidate(input))?.code ?? (validInput(input) ? input.trim() : '');
  }

  function isMirorShareLinkOrCode(input) {
    return findCandidate(input) !== null;
  }

  const SHARE_ORIGIN = 'https://miror.dog';
  const SHARE_PAGE = SHARE_ORIGIN + '/s/';

  function decodeTransport(code) {
    const codec = code.startsWith(COMPAT_PREFIX) ? SafeCodeCodec : SigilCodeCodec;
    return codec.decode(code);
  }

  function toCompatibleCode(code) {
    return SafeCodeCodec.encode(decodeTransport(code.trim()));
  }

  // Keep the original wire bytes, including compression and extensions. The
  // limit applies to the full Sigil before browsers escape its URL fragment.
  function shareCodes(code, bytes = decodeTransport(code)) {
    const branded = code.startsWith('Miror:') ? code.normalize('NFC') : brandedCode(bytes);
    const sigilCode = branded.length <= MAX_SIGIL_CHARS ? branded : null;
    const compatibleCode = SafeCodeCodec.encode(bytes);
    const shareCode = sigilCode ?? compatibleCode;
    return {sigilCode, compatibleCode, shareCode, shareLink: SHARE_PAGE + '#' + shareCode};
  }

  function toShareCode(code) {
    return shareCodes(code.trim()).shareCode;
  }

  function formatMirorShareLink(code) {
    return shareCodes(code.trim()).shareLink;
  }

  const TOO_LARGE = 'Share envelope is too large';
  async function inflateStream(bytes) {
    // Bound both input chunks and accumulated output. A single compressed
    // input chunk can expand by more than 1000x before the next read.
    const stream = new DecompressionStream('deflate');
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

  const isNode = typeof module === 'object' && module.exports && typeof require === 'function';
  async function decompress(bytes) {
    check(bytes.length <= MAX_ENVELOPE_BYTES, TOO_LARGE);
    // Both native platforms require one complete zlib stream. Node can
    // silently leave a second stream or junk unread, so inspect consumption.
    let result;
    try {
      if (!isNode) return await inflateStream(bytes);
      result = require('node:zlib').inflateSync(bytes, { maxOutputLength: MAX_ENVELOPE_BYTES, info: true });
    } catch (error) {
      if (error.code === 'ERR_BUFFER_TOO_LARGE' || error.message === TOO_LARGE) {
        throw new RangeError(TOO_LARGE);
      }
      throw new Error('Unable to decompress this share code');
    }
    check(result.engine.bytesWritten === bytes.length, 'Trailing bytes after compressed share payload');
    return result.buffer;
  }

  // Adaptive identity arithmetic v1. Keep the entire interval, code and
  // products in BigInt. Only bounded model counts and symbols use Number.
  const ARITHMETIC_MASK = 0xFFFFFFFFn;
  const ARITHMETIC_HALF = 0x80000000n;
  const ARITHMETIC_QUARTER = 0x40000000n;
  const ARITHMETIC_THREE_QUARTER = 0xC0000000n;
  const MAX_ARITHMETIC_TOTAL = 1 << 20;
  const ADAPTIVE_RESCALE_TOTAL = 1 << 15;
  const MAX_SYNTHETIC_BITS = 64;
  const MAX_GAMMA_ZEROS = 30;
  const MAX_RICE_QUOTIENT = 1_000_000;
  const utf8 = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true });
  const encoder = new TextEncoder();

  class ArithmeticDecoder {
    constructor(bytes) {
      this.bytes = bytes;
      this.position = 0;
      this.low = 0n;
      this.high = ARITHMETIC_MASK;
      this.code = 0n;
      for (let i = 0; i < 32; i++) this.code = (this.code << 1n) | this.read();
    }

    read() {
      const pos = this.position++;
      if (pos >= this.bytes.length * 8) {
        check(pos < this.bytes.length * 8 + MAX_SYNTHETIC_BITS, 'Arithmetic stream ended unexpectedly');
        return 0n;
      }
      return BigInt((this.bytes[pos >>> 3] >>> (7 - (pos & 7))) & 1);
    }

    scaledValue(total) {
      check(total >= 1 && total <= MAX_ARITHMETIC_TOTAL, 'Invalid arithmetic total');
      check(this.code >= this.low && this.code <= this.high, 'Invalid arithmetic code');
      const span = this.high - this.low + 1n;
      return Number(((this.code - this.low + 1n) * BigInt(total) - 1n) / span);
    }

    consume(start, end, total) {
      check(start >= 0 && start < end && end <= total, 'Invalid arithmetic interval');
      const span = this.high - this.low + 1n;
      this.high = this.low + span * BigInt(end) / BigInt(total) - 1n;
      this.low += span * BigInt(start) / BigInt(total);
      while (true) {
        let offset;
        if (this.high < ARITHMETIC_HALF) offset = 0n;
        else if (this.low >= ARITHMETIC_HALF) offset = ARITHMETIC_HALF;
        else if (this.low >= ARITHMETIC_QUARTER && this.high < ARITHMETIC_THREE_QUARTER) {
          offset = ARITHMETIC_QUARTER;
        } else break;
        this.low = ((this.low - offset) << 1n) & ARITHMETIC_MASK;
        this.high = (((this.high - offset) << 1n) & ARITHMETIC_MASK) | 1n;
        this.code = (((this.code - offset) << 1n) & ARITHMETIC_MASK) | this.read();
      }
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

    decode(decoder) {
      const target = decoder.scaledValue(this.total);
      let low = 0;
      for (let i = 0; i < this.counts.length; i++) {
        const high = low + this.counts[i];
        if (target < high) {
          decoder.consume(low, high, this.total);
          this.counts[i]++;
          if (++this.total >= ADAPTIVE_RESCALE_TOTAL) {
            this.total = 0;
            for (let j = 0; j < this.counts.length; j++) {
              this.counts[j] = (this.counts[j] + 1) >>> 1;
              this.total += this.counts[j];
            }
          }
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
  function dictionary(decoder, count, isSet, spend) {
    const maxLength = isSet ? MAX_SET_ID_CHARS : MAX_PREFIX_CHARS;
    const end = isSet ? 3 : 2;
    const contexts = Array.from({ length: 4 }, () => new AdaptiveModel(end + 1));
    const first = new AdaptiveModel(26);
    const second = new AdaptiveModel(isSet ? 10 : 26);
    const lcp = new AdaptiveModel(16);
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

    // Bound the cumulative cost as well as each item. Repetitive dictionaries
    // can otherwise expand thousands of times beyond their encoded length.
    let remaining = MAX_TOTAL_IDENTITY_CHARS;
    function spend(amount) {
      remaining -= amount;
      check(remaining >= 0, 'Decoded identity data is too large');
    }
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
    column('printingType', ['Standard', 'Holo', 'Rev Holo', 'Reverse Holo']);
    column('rawCondition', ['NM', 'LP', 'MP', 'HP', 'DMG', null]);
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
    rows.sort(comparePhysical);
    for (let i = 1; i < rows.length; i++) {
      check(comparePhysical(rows[i - 1], rows[i]) !== 0, 'Duplicate physical entries');
    }
    return rows;
  }

  class EnvelopeReader {
    constructor(bytes) {
      this.bytes = bytes;
      this.position = 0;
    }

    read(size) {
      const start = this.position;
      this.position += size;
      check(this.position <= this.bytes.length, 'Unexpected end of share payload');
      return this.bytes.subarray(start, this.position);
    }

    uleb() {
      let value = 0;
      for (let i = 0; i < 5; i++) {
        const byte = this.read(1)[0];
        value += (byte & 127) * 2 ** (7 * i);
        if (byte < 128) {
          check(value <= MAX_INT, 'ULEB128 overflow');
          check(i === 0 || byte !== 0, 'Noncanonical ULEB128');
          return value;
        }
      }
      throw new Error('ULEB128 is too long');
    }
  }

  const AdaptiveIdentityCodec = {
    decode(bytes) {
      check(bytes.length <= MAX_ENVELOPE_BYTES, TOO_LARGE);
      const cursor = new EnvelopeReader(bytes);
      check(isMS(cursor.read(2)), 'Unknown share payload magic');
      const version = cursor.read(1)[0];
      check(version === 1, 'Unsupported adaptive identity version ' + version);
      const type = cursor.read(1)[0];
      check(type === 1, 'Unsupported adaptive share type ' + type);
      const metadata = { schemaVersion: cursor.uleb(), catalogAssetVersion: cursor.uleb() };
      const coreSize = cursor.uleb();
      check(coreSize > 0 && coreSize <= MAX_CORE_BYTES, 'Invalid core length');
      const core = cursor.read(coreSize);

      const count = cursor.uleb();
      check(count <= MAX_EXTENSIONS, 'Too many share extensions');
      let previous = 0;
      let total = 0;
      for (let i = 0; i < count; i++) {
        const id = cursor.uleb();
        check(id > previous, 'Extension IDs must be positive and strictly ascending');
        previous = id;
        const size = cursor.uleb();
        total += size;
        check(size <= MAX_EXTENSION_BYTES && total <= MAX_TOTAL_EXTENSION_BYTES, 'Share extension is too large');
        cursor.read(size);
      }
      check(cursor.position === bytes.length, 'Trailing bytes after share payload');

      const decoder = new ArithmeticDecoder(core);
      const entries = decodePhysicalRows(decoder, decodeIdentities(decoder));
      return { metadata, encodingMode: 'IDENTITY_ARITH_V1', entries };
    }
  };

  const ShareManifestBinaryCodec = {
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
    try {
      return ShareManifestBinaryCodec.decode(await decompress(bytes));
    } catch (error) {
      // CollectionScreen can send the manifest directly when it is smaller.
      // Both raw headers start with M, which cannot start a zlib stream.
      // Keep errors from compressed input, including trailing bytes, intact.
      if (!isMS(bytes) && !isMRSH(bytes)) throw error;
      return ShareManifestBinaryCodec.decode(bytes);
    }
  }

  async function decodeShare(input) {
    // A pasted fragment, query or /s/ path is relative to the viewer. Keep
    // platform URI recognition strict and never resolve a supplied authority.
    if (validInput(input)) {
      const text = input.trimStart();
      if (/^[?#]/.test(text)) input = SHARE_PAGE + text;
      else if (/^\/s[/?#]/.test(text)) input = SHARE_ORIGIN + text;
    }
    const candidate = resolveCandidate(findCandidate(input));
    check(candidate, 'Paste a Miror Sigil, Compatible Code or share link.');
    const {code} = candidate;
    const bytes = candidate.bytes ?? decodeTransport(code);
    const manifest = await decodeManifestPayload(bytes);
    return { ...manifest, bytes, ...shareCodes(code, bytes) };
  }

  const api = {
    decodeShare, extractMirorCodeFromInput, extractMirorCodeFromDeepLinkUri,
    isMirorShareLinkOrCode, toCompatibleCode, toShareCode, formatMirorShareLink, decompress,
    BaseNCodec, SigilCodeCodec, SafeCodeCodec, ShareManifestBinaryCodec, AdaptiveIdentityCodec,
    PRACTICAL_V1_SYMBOLS, MAX_ENVELOPE_BYTES
  };
  if (isNode) module.exports = api;
  else globalThis.MirorSigil = api;
})();
