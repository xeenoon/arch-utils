nnoremap <leader>rn :LspRename<CR>

set clipboard=unnamedplus
set hidden
set signcolumn=yes
set background=dark
set t_Co=256
syntax enable
filetype plugin indent on

" Stop Vim using insane default highlights
set cursorline
set nohlsearch

call plug#begin('~/.vim/plugged')
Plug 'prabirshrestha/vim-lsp'
Plug 'mattn/vim-lsp-settings'
call plug#end()

" -----------------------
" Theme: match tmux
" black bg, white fg, green/cyan/yellow accents
" -----------------------

highlight clear

highlight Normal       ctermfg=white     ctermbg=black
highlight NonText      ctermfg=240       ctermbg=black
highlight EndOfBuffer  ctermfg=240 ctermbg=black

highlight LineNr       ctermfg=240  ctermbg=black
highlight CursorLineNr ctermfg=green      ctermbg=black
highlight CursorLine   cterm=NONE         ctermbg=234

highlight SignColumn   ctermbg=black
highlight ColorColumn  ctermbg=235
highlight VertSplit    ctermfg=240  ctermbg=black

highlight StatusLine   ctermfg=black      ctermbg=green     cterm=bold
highlight StatusLineNC ctermfg=white      ctermbg=240
highlight WildMenu     ctermfg=black      ctermbg=green

highlight Visual       ctermfg=NONE       ctermbg=238
highlight Search       ctermfg=black      ctermbg=yellow
highlight IncSearch    ctermfg=black      ctermbg=cyan

highlight Comment      ctermfg=240
highlight Constant     ctermfg=yellow
highlight String       ctermfg=yellow
highlight Character    ctermfg=yellow
highlight Number       ctermfg=yellow
highlight Boolean      ctermfg=yellow

highlight Identifier   ctermfg=white
highlight Function     ctermfg=cyan

highlight Statement    ctermfg=green      cterm=bold
highlight Keyword      ctermfg=green      cterm=bold
highlight Conditional  ctermfg=green      cterm=bold
highlight Repeat       ctermfg=green      cterm=bold
highlight Label        ctermfg=green

highlight Type         ctermfg=cyan
highlight StorageClass ctermfg=cyan
highlight Structure    ctermfg=cyan
highlight Typedef      ctermfg=cyan

highlight PreProc      ctermfg=cyan
highlight Include      ctermfg=cyan
highlight Define       ctermfg=cyan
highlight Macro        ctermfg=cyan

highlight Special      ctermfg=cyan
highlight Operator     ctermfg=white
highlight Todo         ctermfg=black      ctermbg=yellow

highlight Error        ctermfg=white      ctermbg=red
highlight WarningMsg   ctermfg=yellow     ctermbg=black
highlight ErrorMsg     ctermfg=red        ctermbg=black

" Quickfix
highlight QuickFixLine cterm=bold         ctermfg=black      ctermbg=green
highlight qfLineNr     ctermfg=240  ctermbg=black
highlight qfFileName   ctermfg=cyan       ctermbg=black
highlight qfError      ctermfg=red        ctermbg=black
highlight qfWarning    ctermfg=yellow     ctermbg=black

" LSP signs and inline diagnostics
highlight LspErrorText   ctermfg=red      ctermbg=black
highlight LspWarningText ctermfg=yellow   ctermbg=black
highlight LspInformationText ctermfg=cyan ctermbg=black
highlight LspHintText    ctermfg=green    ctermbg=black

highlight LspErrorHighlight   cterm=underline ctermfg=NONE ctermbg=NONE
highlight LspWarningHighlight cterm=underline ctermfg=NONE ctermbg=NONE
highlight LspInformationHighlight cterm=underline ctermfg=NONE ctermbg=NONE
highlight LspHintHighlight    cterm=underline ctermfg=NONE ctermbg=NONE

highlight link LspErrorVirtualText LspErrorText
highlight link LspWarningVirtualText LspWarningText
highlight link LspInformationVirtualText LspInformationText
highlight link LspHintVirtualText LspHintText

" Show diagnostics inline
let g:lsp_diagnostics_enabled = 1
let g:lsp_diagnostics_echo_cursor = 1
let g:lsp_diagnostics_virtual_text_enabled = 1
let g:lsp_diagnostics_signs_enabled = 1

" Less aggressive signs
let g:lsp_diagnostics_signs_error = {'text': 'E>', 'icon': 'E>'}
let g:lsp_diagnostics_signs_warning = {'text': 'W>', 'icon': 'W>'}
let g:lsp_diagnostics_signs_information = {'text': 'I>', 'icon': 'I>'}
let g:lsp_diagnostics_signs_hint = {'text': 'H>', 'icon': 'H>'}

" C/C++ clangd
if executable('clangd')
  augroup lsp_clangd
    autocmd!
    autocmd User lsp_setup call lsp#register_server({
          \ 'name': 'clangd',
          \ 'cmd': {server_info->['clangd']},
          \ 'allowlist': ['c', 'cpp', 'objc', 'objcpp'],
          \ })
  augroup END
endif

function! FindMakefileDir()
    let l:dir = expand('%:p:h')

    while l:dir !=# '/'
        if filereadable(l:dir . '/Makefile') || filereadable(l:dir . '/makefile')
            return l:dir
        endif
        let l:parent = fnamemodify(l:dir, ':h')
        if l:parent ==# l:dir
            break
        endif
        let l:dir = l:parent
    endwhile

    return ''
endfunction

function! SetMakePrg()
    let l:mk = FindMakefileDir()

    if l:mk !=# ''
        let &l:makeprg = 'make -C ' . shellescape(l:mk)
    else
        let &l:makeprg = 'gcc -Wall -Wextra -std=c11 % -o %<'
    endif
endfunction

autocmd BufEnter,BufReadPost *.c,*.h call SetMakePrg()
autocmd QuickFixCmdPost make copen
