-- Turn the page headings of convert_to_epub.py into EPUB page breaks.
-- It runs before word_languages.lua, which would wrap those headings.

local seen = {}

local function page_number(block)
  if block.t ~= "Header" or block.level ~= 6 then return nil end
  return pandoc.utils.stringify(block):match("^ocr%-page (%d+)$")
end

-- A number that the transcription repeats still needs a target of its own.
local function unique_label(number)
  seen[number] = (seen[number] or 0) + 1
  return seen[number] > 1 and number .. "-" .. seen[number] or number
end

local function page_break(label)
  return pandoc.Div({}, pandoc.Attr("page-" .. label, {}, {
    role = "doc-pagebreak", ["aria-label"] = label:match("^%d+"),
    ["epub:type"] = "pagebreak",
  }))
end

-- Pandoc starts a new file at each first-level heading, so a break just before
-- one would end the previous file. The heading carries it to its own file.
local function place_breaks(document)
  local blocks, waiting = pandoc.Blocks {}, {}
  for _, block in ipairs(document.blocks) do
    local number = page_number(block)
    if number then
      table.insert(waiting, unique_label(number))
    else
      if block.t == "Header" and block.level == 1 and #waiting > 0 then
        block.attributes["data-pages"] = table.concat(waiting, " ")
      else
        for _, page in ipairs(waiting) do blocks:insert(page_break(page)) end
      end
      waiting = {}
      blocks:insert(block)
    end
  end
  for _, page in ipairs(waiting) do blocks:insert(page_break(page)) end
  document.blocks = blocks
  return document
end

-- Unclosed tags of the transcription would make the XHTML unreadable. Word
-- files lose them too; word_languages.lua still needs the line breaks.
local function drop_html(raw)
  if raw.format:match("html") and not raw.text:lower():match("^<br%s*/?>$") then
    return {}
  end
end

return {{RawInline = drop_html, RawBlock = drop_html, Pandoc = place_breaks}}
