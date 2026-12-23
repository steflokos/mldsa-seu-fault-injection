$pdf_mode = 1;

# pdflatex and biber from the PATH; on Windows the TeX Live 2026 folder is used when it is not on the PATH.
my $tl = 'C:/texlive/2026/bin/windows';
my $bin = -e "$tl/pdflatex.exe" ? "\"$tl/" : '';
my $exe = $bin ? '.exe"' : '';
$pdflatex = "${bin}pdflatex${exe} -interaction=nonstopmode -synctex=1 %O %S";
$biber = "${bin}biber${exe} %O %S";
$out_dir = 'build';
