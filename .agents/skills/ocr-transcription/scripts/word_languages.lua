-- Tag each run with its own language, so screen readers switch voices in Word
-- and EPUB files.
-- Pandoc would otherwise mark every run of a right-to-left document as Arabic.

local base_direction = "ltr"
local latin_language = "en-US"
local is_epub = FORMAT:match("epub") ~= nil

-- Arabic digits, commas and verse brackets count as Arabic, not as neutral.
local ARABIC_RANGES = {
  {0x060C, 0x060C}, {0x061B, 0x061B}, {0x061F, 0x06FF}, {0x0750, 0x077F},
  {0x08A0, 0x08FF}, {0xFB50, 0xFDFF}, {0xFE70, 0xFEFC},
}
local LATIN_RANGES = {
  {0x41, 0x5A}, {0x61, 0x7A}, {0xC0, 0xD6}, {0xD8, 0xF6}, {0xF8, 0x024F},
  {0x1E00, 0x1EFF},
}

local function in_ranges(code_point, ranges)
  for _, range in ipairs(ranges) do
    if code_point >= range[1] and code_point <= range[2] then return true end
  end
  return false
end

local function script_of(code_point)
  if in_ranges(code_point, ARABIC_RANGES) then return "rtl" end
  if in_ranges(code_point, LATIN_RANGES) then return "ltr" end
  return nil
end

local function first_script(text)
  for _, code_point in utf8.codes(text) do
    local script = script_of(code_point)
    if script then return script end
  end
  return nil
end

-- Name what a character is: a script, a digit, or a neutral mark.
local function kind_of(character)
  local code_point = utf8.codepoint(character)
  local script = script_of(code_point)
  if script then return script end
  if code_point >= 0x30 and code_point <= 0x39 then return "digit" end
  return "neutral"
end

-- "و(ML)" holds two scripts and two brackets, and each may need its own run.
local function split_by_kind(text)
  local pieces, piece, piece_kind = {}, "", nil
  for _, code_point in utf8.codes(text) do
    local character = utf8.char(code_point)
    local kind = kind_of(character)
    -- Neutral marks stay single, so each bracket can find its partner.
    if piece_kind and (kind ~= piece_kind or kind == "neutral") then
      table.insert(pieces, {text = piece, kind = piece_kind})
      piece = ""
    end
    piece, piece_kind = piece .. character, kind
  end
  if piece_kind then table.insert(pieces, {text = piece, kind = piece_kind}) end
  return pieces
end

-- convert_to_docx.py shifts Arabic marks here to keep Pandoc from altering them.
local MARK_SHIELD_OFFSET = 0xF0000

local function restore_text(text)
  return (text:gsub(utf8.charpattern, function(character)
    local mark = utf8.codepoint(character) - MARK_SHIELD_OFFSET
    if mark >= 0x0610 and mark <= 0x08FF then return utf8.char(mark) end
  end))
end

local function restore_marks(element)
  element.text = restore_text(element.text)
  return element
end

-- "[الكهف: ١٣](١)" is a verse reference and a note number, not a link.
local function keep_false_link(link)
  local target = link.target:lower()
  -- Real addresses only, since "Note:5" is no address either.
  for _, address in ipairs({"^https?://", "^mailto:", "^#"}) do
    if target:match(address) then return nil end
  end
  local inlines = pandoc.Inlines {pandoc.Str("[")}
  inlines:extend(link.content)
  inlines:insert(pandoc.Str("](" .. restore_text(link.target) .. ")"))
  return inlines
end

local function foreign_attributes()
  if base_direction == "rtl" then
    return pandoc.Attr("", {}, {dir = "ltr", lang = latin_language})
  end
  if is_epub then return pandoc.Attr("", {}, {dir = "rtl", lang = "ar"}) end
  -- Word takes the language of right-to-left runs from the document default.
  return pandoc.Attr("", {}, {dir = "rtl"})
end

local function read_settings(meta)
  base_direction = pandoc.utils.stringify(meta.dir or base_direction)
  latin_language = pandoc.utils.stringify(meta["latin-lang"] or latin_language)
end

local OPENING_BRACKETS = {[")"] = "(", ["]"] = "[", ["}"] = "{"}
-- These end a word such as "C++", "C#" or "50%", unlike a full stop.
local WORD_ENDINGS = "^[+#%%&_]$"
-- A digit joins the words before it across these, as in "Python 3.12".
local NUMBER_LINKS = "^[%s.:/_+#-]*$"

local function insert_text(inlines, inline)
  local last = inlines[#inlines]
  if inline.t == "Str" and last and last.t == "Str" then
    last.text = last.text .. inline.text
  else
    inlines:insert(inline)
  end
end

local function count_of(text, character)
  return select(2, text:gsub("%" .. character, ""))
end

-- Whether a mark or digit belongs to the foreign words it follows. "waiting"
-- is the text between them, which stays outside unless more words follow.
local function continues_run(piece, run_text, waiting)
  if piece.kind == "digit" then
    return base_direction == "rtl" and waiting:match(NUMBER_LINKS) ~= nil
  end
  local opening = OPENING_BRACKETS[piece.text]
  if opening then
    local text = run_text .. waiting
    return count_of(text, opening) > count_of(text, piece.text)
      and (waiting == "" or waiting == opening)
  end
  return waiting == "" and piece.text:match(WORD_ENDINGS) ~= nil
end

local function tag_foreign_runs(inlines)
  local tagged = pandoc.Inlines {}
  local run, waiting = pandoc.Inlines {}, pandoc.Inlines {}
  local function close_run()
    if #run > 0 then tagged:insert(pandoc.Span(run, foreign_attributes())) end
    for _, inline in ipairs(waiting) do insert_text(tagged, inline) end
    run, waiting = pandoc.Inlines {}, pandoc.Inlines {}
  end
  local function add(inline, piece)
    local is_script = piece.kind == "rtl" or piece.kind == "ltr"
    local joins = is_script and piece.kind ~= base_direction
    if not is_script and #run > 0 then
      joins = continues_run(
        piece, pandoc.utils.stringify(run), pandoc.utils.stringify(waiting))
    end
    if joins then
      for _, held in ipairs(waiting) do insert_text(run, held) end
      insert_text(run, inline)
      waiting = pandoc.Inlines {}
    elseif is_script or #run == 0 then
      close_run()
      insert_text(tagged, inline)
    else
      waiting:insert(inline)
    end
  end
  for _, inline in ipairs(inlines) do
    if inline.t == "Str" then
      for _, piece in ipairs(split_by_kind(inline.text)) do
        add(pandoc.Str(piece.text), piece)
      end
    elseif inline.t == "Code" then
      add(inline, {text = inline.text, kind = first_script(inline.text) or "neutral"})
    elseif inline.t == "Space" and #run > 0 then
      waiting:insert(inline)
    else
      close_run()
      tagged:insert(inline)
    end
  end
  close_run()
  return tagged
end

-- Pandoc drops raw HTML from Word files, which would join "a<br>b" as "ab".
local function keep_line_break(raw)
  if raw.format:match("html") and raw.text:lower():match("^<br%s*/?>$") then
    return pandoc.LineBreak()
  end
end

-- A paragraph wholly in the other script also needs its own direction.
local function direct_foreign_block(block)
  local text = pandoc.utils.stringify(block)
  local has_base, has_foreign = false, false
  for _, code_point in utf8.codes(text) do
    local script = script_of(code_point)
    has_base = has_base or script == base_direction
    has_foreign = has_foreign or (script and script ~= base_direction)
  end
  if has_foreign and not has_base then
    local direction = base_direction == "rtl" and "ltr" or "rtl"
    -- Inside a Div, the heading would be missing from the EPUB contents.
    if is_epub and block.t == "Header" then
      block.attributes.dir = direction
      return block
    end
    return pandoc.Div({block}, pandoc.Attr("", {}, {dir = direction}))
  end
end

return {
  {Meta = read_settings, Str = restore_marks, Code = restore_marks,
   CodeBlock = restore_marks, Math = restore_marks, Link = keep_false_link},
  {Inlines = tag_foreign_runs, RawInline = keep_line_break},
  {Para = direct_foreign_block, Header = direct_foreign_block},
}
