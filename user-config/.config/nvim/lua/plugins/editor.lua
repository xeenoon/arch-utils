return {
  {
    "hrsh7th/nvim-cmp",
    dependencies = {
      "hrsh7th/cmp-nvim-lsp",
      "hrsh7th/cmp-buffer",
      "hrsh7th/cmp-path",
      "L3MON4D3/LuaSnip",
    },
    config = function()
      local cmp = require("cmp")
      local luasnip = require("luasnip")

      cmp.setup({
        snippet = {
          expand = function(args)
            luasnip.lsp_expand(args.body)
          end,
        },
        mapping = cmp.mapping.preset.insert({
          ["<C-Space>"] = cmp.mapping.complete(),
          ["<C-e>"] = cmp.mapping.abort(),
          ["<CR>"] = cmp.mapping.confirm({ select = true }),
        }),
        sources = cmp.config.sources({
          { name = "nvim_lsp" },
          { name = "path" },
        }, {
          { name = "buffer" },
        }),
      })
    end,
  },
  {
    "nvim-treesitter/nvim-treesitter",
    branch = "main",
    lazy = false,
    build = function()
      if vim.fn.executable("tree-sitter") == 1 then
        require("nvim-treesitter").install({
          "c",
          "cpp",
          "cmake",
          "make",
          "lua",
          "vim",
          "vimdoc",
          "markdown",
          "markdown_inline",
        }):wait(300000)

        vim.cmd("TSUpdate")
      end
    end,
    config = function()
      vim.api.nvim_create_autocmd("FileType", {
        pattern = { "c", "cpp", "cmake", "make", "lua", "vim", "markdown" },
        callback = function(args)
          local max_filesize = 200 * 1024
          local ok, stats = pcall(vim.uv.fs_stat, vim.api.nvim_buf_get_name(args.buf))

          if not (ok and stats and stats.size > max_filesize) then
            pcall(vim.treesitter.start, args.buf)
          end
        end,
      })
    end,
  },
}
