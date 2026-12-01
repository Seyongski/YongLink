using System;
using System.Windows;
using System.Windows.Media;

namespace YongLink;

// Fixed-size render surface: changing history does not invalidate desired size.
// No per-sample UI element or PointCollection, and identical history is a no-op.
internal sealed class PerfMonitorLine : FrameworkElement
{
    internal const int Capacity=20;
    readonly Point[] points=new Point[Capacity];
    int count;
    StreamGeometry? geometry;
    internal int Count=>count;
    internal Point PointAt(int index)=>index>=0&&index<count?points[index]:throw new ArgumentOutOfRangeException(nameof(index));
    public static readonly DependencyProperty LinePenProperty=DependencyProperty.Register(nameof(LinePen),typeof(Pen),typeof(PerfMonitorLine),new FrameworkPropertyMetadata(null,FrameworkPropertyMetadataOptions.AffectsRender));
    public Pen? LinePen{get=>(Pen?)GetValue(LinePenProperty);set=>SetValue(LinePenProperty,value);}
    internal bool SetPoints(ReadOnlySpan<Point> next){
        if(next.Length>Capacity)throw new ArgumentOutOfRangeException(nameof(next));
        if(count==next.Length&&next.SequenceEqual(points.AsSpan(0,count)))return false;
        next.CopyTo(points);count=next.Length;
        if(count<2)geometry=null;
        else{
            var g=new StreamGeometry();
            using(var dc=g.Open()){
                dc.BeginFigure(points[0],false,false);
                for(int i=1;i<count;i++)dc.LineTo(points[i],true,false);
            }
            g.Freeze();geometry=g;
        }
        InvalidateVisual();return true;
    }
    internal void Clear()=>SetPoints(ReadOnlySpan<Point>.Empty);
    protected override void OnRender(DrawingContext dc){base.OnRender(dc);if(geometry!=null&&LinePen!=null)dc.DrawGeometry(null,LinePen,geometry);}
}
