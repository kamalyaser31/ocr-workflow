-- Tag each run with its own language, so screen readers switch voices in Word.
-- Pandoc would otherwise mark every run of a right-to-left document as Arabic.

local base_direction = "ltr"
local latin_language = "en-US"

local ARABIC_RANGES = {
  {0x0620, 0x065F}, {0x066E, 0x06D3}, {0x06D5, 0x06ED}, {0x06FA, 0x06FF},
  {0x0750, 0x077F}, {0x08A0, 0x08FF}, {0xFB50, 0xFD3D}, {0xFD50, 0xFDFF},
  {0xFE70, 0xFEFC},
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

-- "و(ML" holds two scripts in one word, and each needs its own run.
local function split_by_script(text)
  local pieces, piece, piece_script = pandoc.Inlines {}, "", nil
  for _, code_point in utf8.codes(text) do
    local script = script_of(code_point)
    if script and piece_script and script ~= piece_script then
      pieces:insert(pandoc.Str(piece))
      piece = ""
    end
    piece_script = script or piece_script
    piece = piece .. utf8.char(code_point)
  end
  pieces:insert(pandoc.Str(piece))
  return pieces
end

-- convert_to_docx.py shifts Arabic marks here to keep Pandoc from altering them.
local MARK_SHIELD_OFFSET = 0xF0000

local function restore_marks(element)
  element.text = element.text:gsub(utf8.charpattern, function(character)
    local mark = utf8.codepoint(character) - MARK_SHIELD_OFFSET
    if mark >= 0x0610 and mark <= 0x08FF then return utf8.char(mark) end
  end)
  return element
end

local function foreign_attributes()
  if base_direction == "rtl" then
    return pandoc.Attr("", {}, {dir = "ltr", lang = latin_language})
  end
  -- Word takes the language of right-to-left runs from the document default.
  return pandoc.Attr("", {}, {dir = "rtl"})
end

local function read_settings(meta)
  base_direction = pandoc.utils.stringify(meta.dir or base_direction)
  latin_language = pandoc.utils.stringify(meta["latin-lang"] or latin_language)
end

local function tag_foreign_runs(inlines)
  local tagged = pandoc.Inlines {}
  local run, spaces = pandoc.Inlines {}, pandoc.Inlines {}
  local function close_run()
    if #run > 0 then tagged:insert(pandoc.Span(run, foreign_attributes())) end
    tagged:extend(spaces)
    run, spaces = pandoc.Inlines {}, pandoc.Inlines {}
  end
  local function add(inline)
    local is_text = inline.t == "Str" or inline.t == "Code"
    local script = is_text and first_script(inline.text)
    if script and script ~= base_direction then
      run:extend(spaces)
      run:insert(inline)
      spaces = pandoc.Inlines {}
    elseif inline.t == "Space" and #run > 0 then
      spaces:insert(inline)
    else
      close_run()
      tagged:insert(inline)
    end
  end
  for _, inline in ipairs(inlines) do
    if inline.t == "Str" then
      split_by_script(inline.text):map(add)
    else
      add(inline)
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
    return pandoc.Div({block}, pandoc.Attr("", {}, {dir = direction}))
  end
end

return {
  {Meta = read_settings, Str = restore_marks, Code = restore_marks,
   CodeBlock = restore_marks, Math = restore_marks},
  {Inlines = tag_foreign_runs, RawInline = keep_line_break},
  {Para = direct_foreign_block, Header = direct_foreign_block},
}
