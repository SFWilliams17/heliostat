#!/bin/bash
# Make the reference clip: 240 frames of 1920x1080 at 60 fps, 4:2:0, BT.709 limited range, in three parts of 80
# frames (a Mandelbrot zoom, the testsrc2 pattern, moving gradients with grain). The top left corner carries the
# frame number as ten 32x32 blocks (white = 1, least significant first), then a white block and a black one.
set -e
mkdir -p ~/quality && cd ~/quality
bits=""
for i in 0 1 2 3 4 5 6 7 8 9; do
  bits="$bits,drawbox=x=$((32*i)):y=0:w=32:h=32:color=white:t=fill:enable='eq(mod(floor(n/pow(2,$i)),2),1)'"
done
to420="scale=out_color_matrix=bt709:out_range=tv,format=yuv420p"
graph="[0:v]trim=end_frame=80,setpts=PTS-STARTPTS,$to420[a];"
graph="$graph[1:v]trim=end_frame=80,setpts=PTS-STARTPTS,$to420[b];"
graph="$graph[2:v]trim=end_frame=80,setpts=PTS-STARTPTS,noise=alls=6:allf=t,$to420[c];"
graph="$graph[a][b][c]concat=n=3:v=1,drawbox=x=0:y=0:w=384:h=32:color=black:t=fill"
graph="$graph,drawbox=x=320:y=0:w=32:h=32:color=white:t=fill$bits[v]"
ffmpeg -nostdin -hide_banner -loglevel error -y -f lavfi -i "mandelbrot=s=1920x1080:r=60:end_scale=0.05" -f lavfi -i "testsrc2=s=1920x1080:r=60" -f lavfi -i "gradients=s=1920x1080:r=60:n=5:speed=0.08" -filter_complex "$graph" -map "[v]" -frames:v 240 -r 60 -pix_fmt yuv420p -f yuv4mpegpipe ref.y4m
ls -la ref.y4m
head -c 120 ref.y4m | head -1
