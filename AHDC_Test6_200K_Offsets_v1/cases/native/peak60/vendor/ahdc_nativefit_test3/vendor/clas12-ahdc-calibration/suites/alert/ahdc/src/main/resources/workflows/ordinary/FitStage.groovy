/* Pure-software Run 022522 fit stage: three native GROOT approaches.
 * Input rows are the already full-cut selected hits/tracks from a completed recook audit.
 * Gaussian_PSF: native GROOT ParallelSliceFitter public mean + sigma graphs and native fit status.
 * Gaussian_Direct: native GROOT DataFitter with original Gaussian RN objective.
 * Cauchy: one native DataFitter fit per same slice/histogram over the same full distance range.
 * T2D: one native DataFitter fit per layer from native-VALID finite slice centers only.
 * No manual/problematic-VALID intervention, no point replacement, no NaN/Inf replacement.
 * Fit target: doca - the ordinary AHDC::hits.residual, from the same hit row.
 * The same hit cuts use the ordinary residual throughout, including its exact-zero exclusion.
 */
import groovy.json.JsonOutput
import groovy.json.JsonSlurper
import java.nio.charset.StandardCharsets
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.util.zip.GZIPInputStream
import org.jlab.groot.data.H1F
import org.jlab.groot.data.H2F
import org.jlab.groot.data.GraphErrors
import org.jlab.groot.math.F1D
import org.jlab.groot.fitter.DataFitter
import org.jlab.groot.fitter.ParallelSliceFitter

class PureFitStage {
    static final int NT=68
    static final double DT=5.0d
    static final double DY=0.10d
    static final List<String> GROUPS=['SL1_L1','SL2_L1','SL2_L2','SL3_L1','SL3_L2','SL4_L1','SL4_L2','SL5_L1'].asImmutable()
    static final Map<String,Integer> LAYER=[SL1_L1:11,SL2_L1:21,SL2_L2:22,SL3_L1:31,SL3_L2:32,SL4_L1:41,SL4_L2:42,SL5_L1:51].asImmutable()
    static final List<String> PARS=['p1_int','p1_slope','p2_int','p2_slope','p3_int','p3_slope','t1_x0','t1_width','t2_x0','t2_width'].asImmutable()
    static final Set<String> FIXED=['p1_int','p1_slope','t1_x0','t1_width','t2_width'] as Set
    static final String T2D_EXPR="(1.0-1.0/(1.0+exp(-(x-[t1_x0])/[t1_width])))*([p1_int]+[p1_slope]*x)"+
        "+(1.0/(1.0+exp(-(x-[t1_x0])/[t1_width])))*([p2_int]+[p2_slope]*x)*(1.0-1.0/(1.0+exp(-(x-[t2_x0])/[t2_width])))"+
        "+(1.0/(1.0+exp(-(x-[t2_x0])/[t2_width])))*([p3_int]+[p3_slope]*x)"
    static final String CAUCHY_EXPR='[amp]/(1.0+((x-[mean])/[sigma])*((x-[mean])/[sigma]))'
    static void need(boolean ok,String msg){if(!ok)throw new IllegalStateException(msg)}
    static boolean finite(double x){Double.isFinite(x)}
    static String esc(Object x){String s=x==null?'':x.toString();return (s.contains(',')||s.contains('"')||s.contains('\n'))?'"'+s.replace('"','""')+'"':s}
    static void json(File f,Map m){f.parentFile.mkdirs();File t=new File(f.path+'.tmp');t.setText(JsonOutput.prettyPrint(JsonOutput.toJson(m))+'\n','UTF-8');Files.move(t.toPath(),f.toPath(),StandardCopyOption.REPLACE_EXISTING)}
    static PrintWriter writer(File f){f.parentFile.mkdirs();need(!f.exists(),'Refusing to overwrite '+f);new PrintWriter(new BufferedWriter(new OutputStreamWriter(new FileOutputStream(f),StandardCharsets.UTF_8)))}
    static List<String> splitTsv(String s){Arrays.asList(s.split('\t',-1))}
    static List<Map<String,String>> tsv(File f){
        need(f.isFile(),'Missing TSV '+f);List<Map<String,String>> out=[]
        f.withReader('UTF-8'){r->List<String> h=splitTsv(r.readLine());String line;while((line=r.readLine())!=null){if(!line)continue;List<String> v=splitTsv(line);need(v.size()==h.size(),'TSV column mismatch '+f);Map m=[:];for(int i=0;i<h.size();i++)m[h[i]]=v[i];out.add(m)}};out
    }
    static void eachGzipTsv(File f,Closure c){
        need(f.isFile(),'Missing gzip TSV '+f);GZIPInputStream gz=new GZIPInputStream(new FileInputStream(f));BufferedReader r=new BufferedReader(new InputStreamReader(gz,StandardCharsets.UTF_8))
        try{List<String> h=splitTsv(r.readLine());String line;while((line=r.readLine())!=null){if(!line)continue;List<String> v=splitTsv(line);need(v.size()==h.size(),'Gzip TSV column mismatch '+f);Map m=[:];for(int i=0;i<h.size();i++)m[h[i]]=v[i];c(m)}}finally{r.close()}
    }
    static Map req(File f){need(f.isFile(),'Missing request '+f);(Map)new JsonSlurper().parse(f)}
    static String group(int sl,int ly){String g='SL'+sl+'_L'+ly;need(GROUPS.contains(g),'Unexpected layer '+sl+'/'+ly);g}
    static double d(Map m,String k){Double.parseDouble(m[k].toString())}
    static int i(Map m,String k){Integer.parseInt(m[k].toString())}
    static double distanceForFit(Map row){
        String where='source_record='+row.source_record+', hitrow='+row.hitrow
        need(row.containsKey('residual')&&row.containsKey('distance'),'Ordinary residual export missing: '+where)
        double doca=d(row,'doca'),residual=d(row,'residual'),exported=d(row,'distance')
        double distance=doca-residual
        // A failure stops the complete stage. No selected hit is silently dropped.
        need([doca,residual,exported,distance].every{finite((double)it)},'Nonfinite ordinary residual/fit distance; retain evidence and stop: '+where)
        need(residual!=0.0d,'Exact-zero ordinary residual reached selected fit input: '+where)
        need(Math.abs(distance-exported)<=1e-12+1e-12*Math.abs(distance),'Exported ordinary-residual distance mismatch: '+where)
        return distance
    }
    static Map moments(H1F h){double n=0,sum=0,peak=0;for(int b=0;b<h.getDataSize(0);b++){double y=h.getDataY(b),x=h.getDataX(b);n+=y;sum+=y*x;peak=Math.max(peak,y)};double mu=(n>0?sum/n:Double.NaN);double variance=0;for(int b=0;b<h.getDataSize(0);b++){variance+=h.getDataY(b)*Math.pow(h.getDataX(b)-mu,2)};double rms=(n>0?Math.sqrt(variance/n):Double.NaN);return [n:n,peak:peak,mean:mu,rms:rms]}
    static H1F h1(String name,int[] counts,double lo,double hi){H1F h=new H1F(name,counts.length,lo,hi);for(int b=0;b<counts.length;b++){double y=counts[b];h.setBinContent(b,y);h.setBinError(b,y>0?Math.sqrt(y):0.0d)};h}
    static Map gaussian(int[] counts,double lo,double hi,double tlo,double thi){
        // Public GROOT API only. Same Gaussian expression, native RN fit options,
        // initial moments, and >10-hit eligibility as native ParallelSliceFitter.
        H1F h=h1('gaussian_slice',counts,lo,hi);Map mom=moments(h)
        boolean attempted=mom.n>10&&finite((double)mom.rms)&&((double)mom.rms)>0.0d
        if(!attempted)return [attempted:false,native_valid:false,usable:false,amp:Double.NaN,center:Double.NaN,width:Double.NaN,width_abs:Double.NaN,t2d_error:Double.NaN,fit_options:'RN',exception:'INSUFFICIENT_NATIVE_COUNTS_OR_ZERO_RMS']
        F1D f=new F1D('gaussian','[amp]*gaus(x,[mean],[sigma])',lo,hi)
        need(f.getNPars()==3,'Unexpected native Gaussian parameter count')
        Map<String,Double> seeds=[amp:(double)mom.peak,mean:(double)mom.mean,sigma:(double)mom.rms]
        for(int k=0;k<f.getNPars();k++){
            String par=f.parameter(k).name();need(seeds.containsKey(par),'Unexpected Gaussian parameter '+par)
            f.setParameter(k,seeds[par]);if(par=='sigma')f.setParLimits(k,0.0d,Double.MAX_VALUE)
        }
        f.setFitValid(false);String error=''
        try{DataFitter.fit(f,h,'RN')}catch(Throwable t){error=t.toString()}
        Map<String,Double> result=[:];for(int k=0;k<f.getNPars();k++)result[f.parameter(k).name()]=f.getParameter(k)
        double amp=result.amp,mu=result.mean,sig=result.sigma;boolean nv=f.isFitValid()
        boolean usable=nv&&finite(amp)&&finite(mu)&&finite(sig)&&sig!=0.0d&&error==''
        [attempted:true,native_valid:nv,usable:usable,amp:amp,center:mu,width:sig,width_abs:Math.abs(sig),t2d_error:Math.abs(sig),fit_options:'RN',exception:error]
    }
    static Map cauchy(int[] counts,double lo,double hi){
        H1F h=h1('cauchy_slice',counts,lo,hi);Map mom=moments(h);boolean attempted=mom.n>10&&finite((double)mom.rms)&&((double)mom.rms)>0
        if(!attempted)return [attempted:false,native_valid:false,usable:false,amp:Double.NaN,center:Double.NaN,width:Double.NaN,width_abs:Double.NaN,t2d_error:Double.NaN,fit_options:'RNV',exception:'INSUFFICIENT_NATIVE_COUNTS_OR_ZERO_RMS']
        F1D f=new F1D('cauchy',CAUCHY_EXPR,lo,hi);f.setParameter(0,(double)mom.peak);f.setParameter(1,(double)mom.mean);f.setParameter(2,(double)mom.rms);f.setFitValid(false)
        String ex='';try{DataFitter.fit(f,h,'RNV')}catch(Throwable t){ex=t.toString()}
        double amp=f.getParameter(0),mu=f.getParameter(1),gam=f.getParameter(2);boolean nv=f.isFitValid();boolean usable=nv&&finite(amp)&&finite(mu)&&finite(gam)&&gam!=0.0d&&ex==''
        [attempted:true,native_valid:nv,usable:usable,amp:amp,center:mu,width:gam,width_abs:Math.abs(gam),t2d_error:Math.abs(gam),fit_options:'RNV',exception:ex]
    }
    // One native ParallelSliceFitter call for all 68 time slices of a layer.
    // The two public graphs have identical time coordinates; the mean graph's
    // getDataEY() is the centroid uncertainty and is deliberately NOT used.
    // No attempt is made to infer Minuit VALID/INVALID from graph membership.
    static Map<Integer,Map> parallelGaussian(int[][] cells,double lo,double hi,String group){
        int ny=cells[0].length
        H2F h=new H2F('psf_'+group,NT,0.0d,340.0d,ny,lo,hi)
        int sum=0
        for(int b=0;b<NT;b++)for(int y=0;y<ny;y++){
            if(cells[b][y]>0){h.setBinContent(b,y,(double)cells[b][y]);sum+=cells[b][y]}
        }
        need(Math.abs(h.integral()-sum)<1e-9,'Native H2F histogram count mismatch '+group)
        ParallelSliceFitter fitter=new ParallelSliceFitter(h)
        fitter.setBackgroundOrder(ParallelSliceFitter.NO_BG)
        fitter.setFitMode('RN')
        fitter.setMinEvents(10)
        fitter.fitSlicesX(1)
        GraphErrors means=fitter.getMeanSlices()
        GraphErrors widths=fitter.getSigmaSlices()
        need(means.getDataSize(0)==widths.getDataSize(0),
            'Native ParallelSliceFitter mean/sigma graph sizes differ '+group)
        // Read the original H1F objects through GROOT's public fit inspector.
        // Do not open a window or refit. Keep the mean and sigma graphs as
        // the only sources of the response coordinates and widths.
        List<H1F> originalSlices=[]
        javax.swing.SwingUtilities.invokeAndWait({
            def tabs=fitter.getInspectFitsPane()
            def panels=tabs.getComponents().findAll{it instanceof org.jlab.groot.graphics.EmbeddedCanvasGroup}
            need(panels.size()==1,'Cannot identify native PSF individual fits '+group)
            def panel=panels[0]
            def canvases=panel.getComponents().findAll{it instanceof org.jlab.groot.graphics.EmbeddedCanvas}
            need(canvases.size()==1,'Cannot identify native PSF canvas '+group)
            def canvas=canvases[0]
            while(originalSlices.size()<NT){
                int before=originalSlices.size()
                for(def pad:canvas.getCanvasPads()){
                    def hs=pad.getObjectMap().values().findAll{it instanceof H1F}
                    if(hs.isEmpty()&&originalSlices.size()==NT)continue
                    need(hs.size()==1&&originalSlices.size()<NT,'Ambiguous native PSF histogram '+group)
                    H1F slice=hs[0]
                    need(slice.getName()==h.getName()+'_'+originalSlices.size(),
                         'Unexpected PSF slice identity or order '+group+' '+slice.getName())
                    originalSlices.add(slice)
                }
                need(originalSlices.size()>before,'Missing native PSF histograms '+group)
                if(originalSlices.size()<NT)panel.nextPage()
            }
        } as Runnable)
        need(originalSlices.size()==NT,'Incomplete PSF validity evidence '+group)
        Map<Integer,Map> result=[:]
        for(int k=0;k<means.getDataSize(0);k++){
            double x=means.getDataX(k),sx=widths.getDataX(k)
            need(finite(x)&&finite(sx)&&Math.abs(x-sx)<1e-8,
                'Native PSF mean/sigma slice time mismatch '+group+' point '+k)
            int b=(int)Math.round((x-DT/2.0d)/DT)
            need(b>=0&&b<NT&&Math.abs(x-(b*DT+DT/2.0d))<1e-7,
                'Native PSF time point not on expected 5 ns grid '+group+' time '+x)
            need(!result.containsKey(b),'Duplicate native PSF output bin '+group+' '+b)
            double center=means.getDataY(k),sigma=widths.getDataY(k)
            def original=originalSlices[b].getFunction()
            need(original!=null,'No function for native PSF graph point '+group+' '+b)
            need(Double.compare(original.getParameter(1),center)==0&&Double.compare(original.getParameter(2),sigma)==0,
                 'PSF public graph does not match original slice fit '+group+' '+b)
            boolean nv=original.isFitValid()
            boolean usable=nv&&finite(center)&&finite(sigma)&&sigma!=0.0d
            // Native mean graph getDataEY(k) is NOT a width. Never use it as T2D ey.
            result[b]=[attempted:true,native_valid:nv,
                       usable:usable,amp:Double.NaN,center:center,width:sigma,
                       width_abs:Math.abs(sigma),t2d_error:Math.abs(sigma),
                       fit_options:'RN',exception:(usable?'':(!nv?'NATIVE_INVALID':'NONFINITE_OR_ZERO_NATIVE_PSF_GRAPH_VALUE'))]
        }
        // Retain native status for fits absent from the public vectors.
        // These have no public peak pair and cannot enter the T2D graph.
        for(int b=0;b<NT;b++){
            if(result.containsKey(b))continue
            def original=originalSlices[b].getFunction()
            if(original==null)continue
            result[b]=[attempted:true,native_valid:original.isFitValid(),usable:false,
                       amp:Double.NaN,center:Double.NaN,width:Double.NaN,width_abs:Double.NaN,
                       t2d_error:Double.NaN,fit_options:'RN',exception:'ABSENT_FROM_NATIVE_PSF_PUBLIC_GRAPH']
        }
        return result
    }
    static Map<String,Map<String,Double>> seedByGroup(File table){
        List<Map<String,String>> rows=tsv(table);need(rows.size()==576,'Seed table must contain 576 rows');Map result=[:]
        for(String g:GROUPS){int layer=LAYER[g];List<Map<String,String>> lr=rows.findAll{Integer.parseInt(it.layer)==layer};need(!lr.isEmpty(),'No seed rows '+g);Map<String,Double> s=[:];for(String p:PARS)s[p]=Double.parseDouble(lr[0][p]);for(Map r:lr)for(String p:PARS)need(Double.compare(Double.parseDouble(r[p]),s[p])==0,'Seed parameters vary within '+g+' '+p);need(s.t2_width==10.0d,'Seed t2_width must be exactly 10 ns '+g);result[g]=s};result
    }
    static Map t2d(String g,List<Map> pts,Map<String,Double> seed){
        Map out=[group:g,points:pts.size(),attempted:false,native_valid:false,usable_for_recook:false,exception:'']
        for(String p:PARS){out['seed_'+p]=seed[p];out[p]=Double.NaN;out['error_'+p]=Double.NaN}
        if(pts.size()<=5){out.exception='INSUFFICIENT_VALID_SLICE_POINTS';return out}
        GraphErrors graph=new GraphErrors('t2d_'+g);for(Map p:pts)graph.addPoint((double)p.time,(double)p.center,0.0d,(double)p.ey)
        F1D f=new F1D('t2d_'+g,T2D_EXPR,0.0d,340.0d);need(f.getNPars()==10,'T2D parameter count changed')
        // Native F1D enumerates parameters by their first appearance in the
        // expression, not by the external CCDB column order.  Follow the
        // previously working NativeT2D.java: assign by the native name.
        Set<String> seen=new LinkedHashSet<String>();int fixedCount=0
        for(int k=0;k<f.getNPars();k++){
            String p=f.parameter(k).name()
            need(PARS.contains(p)&&seen.add(p),'Unexpected or duplicated native T2D parameter '+p)
            f.setParameter(k,seed[p])
            if(FIXED.contains(p)){f.setParStep(k,0.0d);fixedCount++}
        }
        need(seen==(PARS as Set)&&fixedCount==5,'Incorrect named T2D parameter/mask mapping')
        f.setFitValid(false);out.attempted=true
        String ex='';try{DataFitter.fit(f,graph,'V')}catch(Throwable t){ex=t.toString()};out.exception=ex;out.native_valid=f.isFitValid()
        boolean finiteAll=true,fixedOk=true
        for(int k=0;k<f.getNPars();k++){
            String p=f.parameter(k).name();double v=f.getParameter(k),er=f.parameter(k).error()
            out[p]=v;out['error_'+p]=er;finiteAll&=finite(v)
            if(FIXED.contains(p))fixedOk&=Double.compare(v,seed[p])==0
        }
        out.fixed_unchanged=fixedOk;out.all_returned_parameters_finite=finiteAll;out.usable_for_recook=(boolean)out.native_valid&&finiteAll&&fixedOk&&ex=='';out.native_chi2=f.getChiSquare();out.native_ndf=f.getNDF();return out
    }
    static void run(File request){
        Map q=req(request);String model=q.model.toString();need(model in ['GAUSSIAN_PSF','GAUSSIAN_DIRECT','CAUCHY'],'Unsupported native model');File out=new File(q.output_dir.toString()).canonicalFile;need(out.isDirectory(),'Output dir missing')
        File hits=new File(q.selected_hits.toString()).canonicalFile,tracks=new File(q.selected_tracks.toString()).canonicalFile,selection=new File(q.selection_json.toString()).canonicalFile,counts=new File(q.counts_json.toString()).canonicalFile,seedTable=new File(q.seed_table.toString()).canonicalFile
        need(q.distance_definition=='doca - residual'&&q.distance_audit,'Wrong or missing fit-distance request')
        Map distanceAudit=req(new File(q.distance_audit.toString()))
        need(distanceAudit.status=='DISTANCE_AUDIT_PASS'&&distanceAudit.distance=='doca - residual'&&distanceAudit.selection_validation_distance=='doca - residual'&&distanceAudit.residual_exact_zero_excluded==true&&distanceAudit.fit_residual_field=='AHDC::hits.residual','Ordinary-residual input audit is missing or failed')
        Map s=(Map)new JsonSlurper().parse(selection);need(s.total_track_adc_min==12500&&s.total_track_adc_comparison=='>='&&s.every_associated_hit_adc_threshold==500&&s.every_associated_hit_adc_comparison=='>'&&s.check_all_associated_hits_before_plotted_hit_cuts==true&&s.all_eight_distinct_layers_after_hit_cuts==true&&s.time_low_ns==0&&s.time_high_exclusive_ns==340&&s.residual_exact_zero_excluded==true&&s.require_exactly_one_hit_per_layer==false&&s.new_chi2_or_dEdx_cut==false&&s.nonfinite_replacements==0,'Selection policy differs from agreed full cuts')
        need(s.distance=='doca - residual'&&s.selection_validation_distance=='doca - residual'&&s.fit_residual_field=='AHDC::hits.residual','Selection and fit-distance metadata disagree')
        Map cj=(Map)new JsonSlurper().parse(counts);need(cj.complete==true&&cj.accounting_pass==true,'Input count audit not complete')
        Map<String,Map> tr=[:];eachGzipTsv(tracks){r->int rec=i(r,'source_record'),id=i(r,'id');double sum=d(r,'sum_adc');need(id>0&&finite(sum)&&sum>=12500,'Selected track violates track rule');String k=rec+':'+id;need(!tr.containsKey(k),'Duplicate selected track');tr[k]=r}
        Map<String,List<double[]>> pts=[:];GROUPS.each{pts[it]=[]};Map<String,Set<String>> layers=[:].withDefault{new LinkedHashSet<String>()};long rows=0
        eachGzipTsv(hits){r->int rec=i(r,'source_record'),tid=i(r,'trackid');String tk=rec+':'+tid;need(tid>0&&tr.containsKey(tk),'Selected hit has no positive selected track');double adc=d(r,'adc'),time=d(r,'time'),doca=d(r,'doca'),res=d(r,'residual'),exported=d(r,'distance');need([adc,time,doca,res,exported].every{finite((double)it)},'Nonfinite row reached fitting input');need(adc>500&&time>=0&&time<340&&res!=0.0d,'Selected hit violates full cuts');String g=group(i(r,'superlayer'),i(r,'layer'));double distance=distanceForFit(r);pts[g].add([time,distance] as double[]);layers[tk].add(g);rows++}
        tr.keySet().each{need(layers[it]==(GROUPS as Set),'Selected track lacks all eight layers: '+it)};need(rows==((Number)cj.windows[0].selected_hits).longValue(),'Selected hit count differs from audited count')
        Map<String,Map<String,Double>> seeds=seedByGroup(seedTable)
        PrintWriter sw=writer(new File(out,'Slices.csv'));sw.println('model,group,bin,time_low_ns,time_high_ns,time_ns,n_hits,native_attempted,native_valid,usable_for_t2d,amplitude,center_mm,width_signed_mm,width_abs_mm,t2d_error_mm,fit_options,exception')
        PrintWriter pw=writer(new File(out,'T2D_Points.csv'));pw.println('model,group,bin,time_ns,center_mm,t2d_error_mm')
        List<Map> t2rows=[];int validSlices=0,usableSlices=0
        try{
            for(String g:GROUPS){List<double[]> gp=pts[g];need(!gp.isEmpty(),'No selected hits in '+g);double min=(gp.collect{it[1]}.min() as double),max=(gp.collect{it[1]}.max() as double);long low=(long)Math.floor(min/DY)-1,high=(long)Math.floor(max/DY)+2;double lo=low*DY,hi=high*DY;int ny=(int)(high-low);need(ny>5&&ny<200000,'Bad distance axis '+g);int[][] cells=new int[NT][ny];for(double[] p:gp){int bx=(int)Math.floor(p[0]/DT),by=(int)Math.floor((p[1]-lo)/DY);need(bx>=0&&bx<NT&&by>=0&&by<ny,'Hit outside histogram '+g);cells[bx][by]++}
                // Native PSF fits each layer's 68 slices internally in parallel.
                // Direct native fits follow the same 5-ns membership without pooling.
                Map<Integer,Map> psfFits=model=='GAUSSIAN_PSF' ? parallelGaussian(cells,lo,hi,g) : [:]
                List<Map> use=[]
                for(int b=0;b<NT;b++){
                    int total=0;for(int y=0;y<ny;y++)total+=cells[b][y]
                    Map fit
                    if(model=='GAUSSIAN_PSF'){
                        fit=psfFits[b] ?: [attempted:(total>10),native_valid:'NO_NATIVE_FIT_FUNCTION',
                              usable:false,amp:Double.NaN,center:Double.NaN,width:Double.NaN,
                              width_abs:Double.NaN,t2d_error:Double.NaN,fit_options:'RN',
                              exception:'ABSENT_FROM_NATIVE_PSF_PUBLIC_GRAPH']
                    }else if(model=='GAUSSIAN_DIRECT')fit=gaussian(cells[b],lo,hi,b*DT,(b+1)*DT)
                    else fit=cauchy(cells[b],lo,hi)
                    if(fit.native_valid==true)validSlices++
                    need(!fit.usable || fit.native_valid==true,'Missing native VALID for '+model+' '+g+' '+b)
                    if(fit.usable){usableSlices++;use.add([bin:b,time:b*DT+DT/2,center:fit.center,ey:fit.t2d_error]);pw.println([model,g,b,b*DT+DT/2,fit.center,fit.t2d_error].join(','))}
                    sw.println([model,g,b,b*DT,(b+1)*DT,b*DT+DT/2,total,fit.attempted,fit.native_valid,fit.usable,fit.amp,fit.center,fit.width,fit.width_abs,fit.t2d_error,fit.fit_options,esc(fit.exception)].join(','))
                    if((b+1)%17==0)println(model+' '+g+' slices '+(b+1)+' / 68')
                }
                Map trr=t2d(g,use,seeds[g]);trr.model=model;t2rows.add(trr);println(model+' T2D '+g+' native='+(trr.native_valid?'VALID':'INVALID')+' usable='+trr.usable_for_recook+' points='+trr.points)
            }
        }finally{sw.close();pw.close()}
        List<String> cols=['model','group','points','attempted','native_valid','usable_for_recook','fixed_unchanged','all_returned_parameters_finite','native_chi2','native_ndf','exception']+PARS.collect{'seed_'+it}+PARS+PARS.collect{'error_'+it}
        PrintWriter tw=writer(new File(out,'T2D.csv'));try{tw.println(cols.join(','));for(Map r:t2rows)tw.println(cols.collect{esc(r[it])}.join(','))}finally{tw.close()}
        int validT2=t2rows.count{it.native_valid==true},usableT2=t2rows.count{it.usable_for_recook==true}
        json(new File(out,'FIT_COMPLETE.json'),[status:'FIT_COMPLETE',distance:'doca - residual',ordinary_residual_field:'AHDC::hits.residual',selection_validation_distance:'doca - residual',residual_exact_zero_excluded:true,model:model,selected_hits:rows,selected_tracks:tr.size(),native_valid_slices:validSlices,psf_public_graph_status:(model=='GAUSSIAN_PSF'?'PUBLIC_GRAPH_PAIR_AND_NATIVE_ISFITVALID':'NOT_APPLICABLE'),usable_slices_for_t2d:usableSlices,native_valid_t2d:validT2,usable_t2d_for_recook:usableT2,t2_width_fixed_ns:10.0d,handoff:(model=='GAUSSIAN_PSF'?'native PSF public mean and sigma with original function isFitValid() and finite nonzero width':'native VALID and finite nonzero width; no problematic-VALID intervention'),invalid_slices_retained:true,psf_unreported_slices_retained:(model=='GAUSSIAN_PSF'),invalid_t2d_retained:true,nonfinite_replacements:0,completed:new Date().toString()])
        println 'FIT COMPLETE '+model+' | accepted slices '+usableSlices+' | usable T2D '+usableT2+' / 8'
    }
    static void selfTest(){
        need(distanceForFit([source_record:'0',hitrow:'0',doca:'1.0',residual:'-0.5',distance:'1.5'])==1.5d,'Ordinary residual subtraction sign changed')
        need(distanceForFit([source_record:'0',hitrow:'1',doca:'1.0',residual:'0.5',distance:'0.5'])==0.5d,'Ordinary residual subtraction changed')
        for(String zero:['0.0','-0.0']){
            boolean failedZero=false
            try{distanceForFit([source_record:'0',hitrow:'2',doca:'1.0',residual:zero,distance:'1.0'])}catch(IllegalStateException expected){failedZero=true}
            need(failedZero,'Exact-zero ordinary residual was accepted for fitting')
        }
        need(distanceForFit([source_record:'0',hitrow:'2',doca:'1.0',residual:'1.0E-100',distance:'1.0'])==1.0d,'A near-zero residual cut was introduced')
        need(distanceForFit([source_record:'0',hitrow:'3',doca:'1.0',residual:'2.0',distance:'-1.0'])==-1.0d,'An unapproved distance clamp or positivity cut was added')
        boolean failedDistance=false
        try{distanceForFit([source_record:'0',hitrow:'4',doca:'1.0',residual:'NaN',distance:'NaN'])}catch(IllegalStateException expected){failedDistance=true}
        need(failedDistance,'Nonfinite ordinary residual did not stop the stage')
        need(GROUPS.size()==8&&PARS.size()==10&&FIXED.size()==5,'Static fit policy');need(LAYER.values().toSet().size()==8,'Layer map')
        int[] counts=new int[81];for(int b=0;b<counts.length;b++){double x=-4.0+(b+0.5)*0.10;counts[b]=(int)Math.round(250.0*Math.exp(-0.5*Math.pow((x-0.35)/0.55,2))+4.0)}
        H1F gh=h1('gaussian_api_probe',counts,-4.0,4.1);Map gm=moments(gh)
        need(gm.n>10&&finite((double)gm.rms)&&gm.rms>0,'Gaussian moment probe failed')
        F1D gf=new F1D('gaussian_api','[amp]*gaus(x,[mean],[sigma])',-4.0,4.1)
        need(gf.getNPars()==3,'Gaussian native DataFitter API changed')
        H1F ch=h1('cauchy_api_probe',counts,-4.0,4.1);Map mom=moments(ch);need(mom.n>10&&finite((double)mom.mean)&&finite((double)mom.rms)&&((double)mom.rms)>0,'Cauchy moment probe failed')
        F1D cf=new F1D('cauchy_api',CAUCHY_EXPR,-4.0,4.1);cf.setParameter(0,(double)mom.peak);cf.setParameter(1,(double)mom.mean);cf.setParameter(2,(double)mom.rms);need(cf.getNPars()==3,'Cauchy parameter count changed');need(Math.abs(cf.evaluate((double)mom.mean)-(double)mom.peak)<1e-9,'Cauchy center evaluation changed')
        F1D tf=new F1D('t2d_api',T2D_EXPR,0.0,340.0);need(tf.getNPars()==10,'T2D parameter count changed')
        Set<String> names=new LinkedHashSet<String>();int nfixed=0
        for(int k=0;k<tf.getNPars();k++){
            String p=tf.parameter(k).name();need(PARS.contains(p)&&names.add(p),'Invalid native named parameter in API preflight')
            tf.setParameter(k,p=='t2_width'?10.0d:0.01d)
            if(FIXED.contains(p)){tf.setParStep(k,0.0d);nfixed++}
        }
        need(names==(PARS as Set)&&nfixed==5,'Native T2D parameter-name/mask probe failed')
        need((0..<tf.getNPars()).any{tf.parameter(it).name()=='t2_width'&&tf.getParameter(it)==10.0d},'T2D t2_width name/value probe failed')
        GraphErrors graph=new GraphErrors('graph_api_probe');graph.addPoint(10.0d,0.1d,0.0d,0.1d);need(graph.getDataSize(0)==1,'GraphErrors API probe failed')
        // Farm preflight executes the REAL public ParallelSliceFitter path, not
        // only a class lookup. The histogram contains one well-populated 5-ns bin.
        int[][] psfProbe=new int[NT][81]
        for(int b=0;b<counts.length;b++)psfProbe[0][b]=counts[b]
        Map<Integer,Map> pr=parallelGaussian(psfProbe,-4.0,4.1,'synthetic_psf_probe')
        need(pr.containsKey(0)&&pr[0].native_valid==true&&pr[0].usable&&pr[0].t2d_error>0,
            'Native public ParallelSliceFitter mean/sigma handoff failed')
        need(!pr.containsKey(1),'Native PSF unexpectedly reported an empty time bin')
        Map gfResult=gaussian(counts,-4.0,4.1,0.0,5.0)
        need(gfResult.attempted&&gfResult.exception=='','Native Gaussian minimizer call failed in farm preflight')
        int[] ct=new int[81]
        for(int b=0;b<ct.length;b++){
            double x=-4.0+(b+0.5)*0.10, z=(x-0.3)/0.65
            ct[b]=(int)Math.round(180.0/(1.0+z*z)+1.0)
        }
        Map cfResult=cauchy(ct,-4.0,4.1)
        need(cfResult.attempted&&cfResult.exception=='','Native Cauchy minimizer call failed in farm preflight')
        println 'FIT CHECK PASS: native Gaussian/Cauchy minimizations executed on synthetic probe; T2D public API checked; no detector fits'
    }
}
if(args.length==1&&args[0]=='--self-test')PureFitStage.selfTest()
else if(args.length==1)PureFitStage.run(new File(args[0]))
else throw new IllegalArgumentException('Usage: FitStage.groovy REQUEST.json | --self-test')
