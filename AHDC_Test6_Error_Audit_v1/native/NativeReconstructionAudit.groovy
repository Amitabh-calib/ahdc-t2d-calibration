import org.apache.commons.math3.linear.ArrayRealVector
import org.apache.commons.math3.linear.MatrixUtils
import org.jlab.clas.pdg.PDGDatabase
import org.jlab.geom.base.ConstantProvider
import org.jlab.geom.detector.alert.AHDC.AlertDCFactory
import org.jlab.geom.detector.alert.AHDC.AlertDCDetector
import org.jlab.geom.prim.Line3D
import org.jlab.rec.ahdc.AHDCCluster.AHDCCluster
import org.jlab.rec.ahdc.DocaCluster.DocaCluster
import org.jlab.rec.ahdc.DocaCluster.DocaClusterRefiner
import org.jlab.rec.ahdc.HelixFit.HelixFitJava
import org.jlab.rec.ahdc.Hit.Hit
import org.jlab.rec.ahdc.KalmanFilter.KFitter
import org.jlab.rec.ahdc.KalmanFilter.KalmanFilter
import org.jlab.rec.ahdc.KalmanFilter.RadialKFHit
import org.jlab.rec.ahdc.KalmanFilter.RadialSurfaceKFHit
import org.jlab.rec.ahdc.KalmanFilter.MaterialMap
import org.jlab.rec.ahdc.KalmanFilter.Propagator
import org.jlab.rec.ahdc.KalmanFilter.RungeKutta4
import org.jlab.rec.ahdc.PreCluster.PreCluster
import org.jlab.rec.ahdc.PreCluster.PreClusterFinder
import org.jlab.rec.alert.AI.GNNPrediction
import org.jlab.rec.alert.Track.Track
import org.jlab.rec.alert.Track.TrackCandidate
import java.util.logging.Handler
import java.util.logging.Level
import java.util.logging.LogRecord
import java.util.logging.Logger

/**
 * Independent Test6 reconstruction audit, built directly around native APIs.
 * It neither loads nor reads any earlier audit macro, prior result JSON, detector
 * event list, or event-position mapping. The installed official classes are not
 * replaced. Fixtures and mathematical/API checks are diagnostic code only.
 *
 * A finite set of counterexamples cannot certify the absence of every bug.
 */
class NativeReconstructionAudit {
    static final String OFFICIAL='https://github.com/JeffersonLab/coatjava/blob/14.2.0/'
    static String alertSource(String path) {OFFICIAL+'reconstruction/alert/src/main/java/'+path}
    static String geometrySource(String path) {OFFICIAL+'common-tools/clas-geometry/src/main/java/'+path}

    static Map check(String id,String title,List<String> source,String scope,Closure body) {
        Map item=[id:id,title:title,source:source,scope:scope]
        try {
            Map measured=body.call()
            boolean hit=measured.remove('reproduced')
            item.putAll(measured)
            item.status=hit?'REPRODUCED':'NOT_REPRODUCED'
        } catch(Throwable failure) {
            item.status='TEST_ERROR';item.expected='The native diagnostic completes.'
            item.observed=[error:failure.toString()]
        }
        return item
    }
    static boolean finite(Object[] values) {values.every{it instanceof Number && Double.isFinite(it.doubleValue())}}
    static Map state(Track t) {
        [x:t.get_X0(),y:t.get_Y0(),z:t.get_Z0(),px:t.get_px(),py:t.get_py(),pz:t.get_pz(),
         path:t.get_path(),chi2:t.get_chi2(),hit_count:t.get_n_hits()]
    }
    static Map helix(def h) {
        [radius:h.get_Rho(),theta_stored:h.get_Theta(),phi_stored:h.get_Phi(),x:h.get_X0(),y:h.get_Y0(),
         z:h.get_Z0(),px:h.get_px(),py:h.get_py(),pz:h.get_pz(),path:h.get_path(),chi2:h.get_Chi2()]
    }

    // New known helix: R=84 mm, theta=55 degrees, z at origin=-8 mm.
    static double[][] knownHelix() {
        double[][] p=new double[9][3]
        for(int i=0;i<p.length;i++) {
            double a=0.36+0.06*i
            p[i]=[84d*Math.sin(a),84d*(1d-Math.cos(a)),
                  -8d+84d*a/Math.tan(Math.toRadians(55d))] as double[]
        }
        return p
    }
    static List<DocaCluster> measuredPoints(double[][] xyz,boolean singleGroup=false) {
        List<DocaCluster> points=[]
        for(int i=0;i<xyz.length;i++) points.add(new DocaCluster(xyz[i][0],xyz[i][1],xyz[i][2],
            1d,11,singleGroup?0:i))
        return points
    }

    // Official geometry with explicit fixture alignment values. No CCDB mutation.
    static AlertDCDetector geometry(double commonRotationDegrees=0d) {
        ConstantProvider fixture=[
            hasConstant:{String name->name.startsWith('/geometry/alert/ahdc/')},
            length:{String name->name.contains('wire_alignment')?576:8},
            getInteger:{String name,int index->0},
            getDouble:{String name,int index->name.contains('layer_alignment')?commonRotationDegrees:0d}
        ] as ConstantProvider
        new AlertDCFactory().createDetectorCLAS(fixture)
    }
    static Hit detectorHit(AlertDCDetector d,int id,int sl,int layer,int wire,double doca=0.75d) {
        Hit h=new Hit(id,sl,layer,wire,doca,1700d,110d)
        h.setWirePosition(d);h.setADC(1700d);h.setToT(120d)
        return h
    }
    static PreCluster singleton(Hit h) {new PreCluster(new ArrayList<Hit>([h]))}
    static List<AHDCCluster> buildGnnComponent(List<Hit> members) {
        // Invoke the actual unchanged conversion used after graph extraction.
        // This does not execute or simulate the neural network itself.
        def converter=GNNPrediction.getDeclaredMethod('buildSuperlayerClusters',List)
        converter.setAccessible(true)
        return (List<AHDCCluster>)converter.invoke(null,members as Object)
    }
    static double stereo(Line3D wire) {
        double a=Math.atan2(wire.end().y(),wire.end().x())-
                 Math.atan2(wire.origin().y(),wire.origin().x())
        Math.atan2(Math.sin(a),Math.cos(a))
    }
    static Map componentOutcome(AlertDCDetector d,double doca) {
        List<Hit> input=[]
        int id=0
        for(def layer:[[1,1],[2,1],[2,2],[3,1],[3,2],[4,1],[4,2],[5,1]])
            input.add(detectorHit(d,++id,layer[0],layer[1],1,doca))
        def clusters=buildGnnComponent(input)
        def points=DocaClusterRefiner.buildRefinedClusters(clusters)
        def fit=new HelixFitJava().helix_fit_with_doca_selection(points,1)
        [finite_input:input.every{h->finite([h.getX(),h.getY(),h.getDoca(),h.getADC(),h.getTime(),
                    h.getLine().origin().z(),h.getLine().end().z()] as Object[])},
         input_hits:input.size(),doca_mm:doca,clusters:clusters.size(),
         cluster_z:clusters.collect{it.get_Z()},refined_z:points.collect{it.get_Z()},
         all_refined_points_finite:points.every{p->finite([p.get_X(),p.get_Y(),p.get_Z()] as Object[])},
         fit:helix(fit)]
    }

    static List<Double> readClassDoubles(Class nativeType) {
        // Read-only JVM constant pool. No bytecode transformation or replacement.
        String entry='/'+nativeType.name.replace('.','/')+'.class'
        DataInputStream bytes=new DataInputStream(nativeType.getResourceAsStream(entry))
        List<Double> found=[]
        try {
            if(Integer.toUnsignedLong(bytes.readInt())!=3405691582L) throw new IOException('Bad class signature')
            bytes.readUnsignedShort();bytes.readUnsignedShort()
            int entries=bytes.readUnsignedShort()
            int cursor=1
            while(cursor<entries) {
                int tag=bytes.readUnsignedByte();cursor++
                switch(tag) {
                    case 1: bytes.readUTF();break
                    case 3: case 4: bytes.skipBytes(4);break
                    case 5: bytes.readLong();cursor++;break
                    case 6: found.add(bytes.readDouble());cursor++;break
                    case 7: case 8: case 16: case 19: case 20: bytes.skipBytes(2);break
                    case 9: case 10: case 11: case 12: case 17: case 18: bytes.skipBytes(4);break
                    case 15: bytes.skipBytes(3);break
                    default: throw new IOException('Unrecognized constant-pool tag '+tag)
                }
            }
        } finally {bytes.close()}
        return found
    }

    // Explicit fault-handling fixture. Missing geometry is intentionally malformed
    // in one candidate only; no malformed input is passed to the good control.
    static Track straightCandidate(boolean missingWire=false) {
        ArrayList<Hit> hits=[]
        for(int i=0;i<8;i++) {
            Hit h=new Hit(i+1,1,1,i+1,0.7d,1200d,90d)
            h.setADC(1200d)
            if(!(missingWire && i==0)) {
                def field=Hit.getDeclaredField('wireLine');field.setAccessible(true)
                field.set(h,new Line3D(32+4*i,0.7d,-180d,32+4*i,0.7d,160d))
            }
            hits.add(h)
        }
        Track t=new Track(new TrackCandidate(hits))
        t.set_trackId(missingWire?17:29)
        t.setPositionAndMomentumVec([0d,0d,-3d,400d,0d,200d] as double[])
        RadialKFHit beam=new RadialKFHit(0d,0d,-3d)
        beam.setMeasurementNoise(MatrixUtils.createRealDiagonalMatrix([0.09d,1e10d,64d] as double[]))
        t.setBeamlineHit(beam)
        return t
    }

    static List<Map> run() {
        List<Map> results=[]
        String hf=alertSource('org/jlab/rec/ahdc/HelixFit/HelixFitJava.java')
        String ho=alertSource('org/jlab/rec/ahdc/HelixFit/HelixFitObject.java')
        String hc=alertSource('org/jlab/rec/ahdc/Hit/Hit.java')
        String pc=alertSource('org/jlab/rec/ahdc/PreCluster/PreCluster.java')
        String cc=alertSource('org/jlab/rec/ahdc/AHDCCluster/AHDCCluster.java')
        String gp=alertSource('org/jlab/rec/alert/AI/GNNPrediction.java')
        String dr=alertSource('org/jlab/rec/ahdc/DocaCluster/DocaClusterRefiner.java')
        String gf=geometrySource('org/jlab/geom/detector/alert/AHDC/AlertDCFactory.java')
        AlertDCDetector ideal=geometry()

        results.add(check('AHDC_PATH_ANGLE_UNITS','Seed path applies the degree conversion to radians',
            [hf+'#L1000-L1072',hf+'#L1272-L1286'],
            'Normal DOCA-selected helix seed path and seed dEdx; not a measured final-KF path effect.',{
            def h=new HelixFitJava().helix_fit_with_doca_selection(measuredPoints(knownHelix()),1)
            double expected=2d*84d*(Math.asin(70d/(2d*84d))-Math.asin(30d/(2d*84d)))/Math.sin(Math.toRadians(55d))
            boolean recoveredKnownShape=Math.abs(Math.abs(h.get_Rho())-84d)<0.05d && Math.abs(h.get_Theta()-55d)<0.05d
            [reproduced:recoveredKnownShape && Math.abs(h.get_path()-expected)>expected,
             expected:[known_helix_path_between_radii_30_70_mm:expected],
             observed:[native:helix(h),native_over_expected:h.get_path()/expected],
             controls:[known_radius_and_polar_angle_recovered:recoveredKnownShape],
             reason:'The helper expects degrees, but the caller converts the fitted angle to degrees only after computing path.']
        }))

        results.add(check('AHDC_FALLBACK_ANGLE_UNITS','Fallback angles use a different unit from the public result',
            [hf+'#L1094-L1144',hf+'#L1240-L1247',ho+'#L89-L101'],
            'Conditional DOCA-selection fallback. The fixture explicitly forces this branch; production frequency remains unmeasured.',{
            double[][] points=knownHelix()
            def control=new HelixFitJava().HelixFitWeighted(points.length,points,null,1)
            def fallback=new HelixFitJava().helix_fit_with_doca_selection(measuredPoints(points,true),1)
            boolean anglesMatchAfterConversion=Math.abs(Math.toDegrees(fallback.get_Theta())-control.get_Theta())<1e-9
            [reproduced:anglesMatchAfterConversion && Math.abs(fallback.get_pz()-control.get_pz())>100d,
             expected:[angle_unit:'degrees',control:helix(control)],observed:helix(fallback),
             controls:[same_input_points:true,angles_match_after_radian_conversion:anglesMatchAfterConversion],
             reason:'Fallback returns the raw-radian helper result; momentum accessors interpret its angles as degrees.']
        }))

        results.add(check('AHDC_HELIX_CHI2_OUTPUT','Native helper loses its chi-square output',
            [hf+'#L209-L280',hf+'#L565-L577',hf+'#L883-L969'],
            'Weighted/public helix and fallback score. The normal DOCA path overwrites this score, so this is not the score for every seed.',{
            double[][] points=knownHelix();points[4][2]+=7.5d
            def fitted=new HelixFitJava().HelixFitWeighted(points.length,points,null,1)
            // Nonzero scatter in z versus known circular arc is independently
            // unavoidable; the middle point departs from the other eight.
            double n=points.length, sx=0d,sy=0d,sxx=0d,sxy=0d
            for(int i=0;i<n;i++) {double x=84d*(0.36d+0.06d*i);sx+=x;sy+=points[i][2];sxx+=x*x;sxy+=x*points[i][2]}
            double slope=(n*sxy-sx*sy)/(n*sxx-sx*sx),offset=(sy-slope*sx)/n
            double scatter=0d
            for(int i=0;i<n;i++) scatter+=Math.pow(points[i][2]-offset-slope*84d*(0.36d+0.06d*i),2)
            [reproduced:finite([fitted.get_Rho(),fitted.get_Theta()] as Object[]) && fitted.get_Chi2()==0d && scatter>1d,
             expected:'A positive residual score for the deliberately nonhelical finite points.',
             observed:[native_chi2:fitted.get_Chi2(),independent_minimum_z_scatter_mm2:scatter,native:helix(fitted)],
             controls:[outlier_z_mm:7.5d,input_points:points.length],
             reason:'Primitive double output arguments in Java do not return the helper\'s updated chi-square values.']
        }))

        results.add(check('AHDC_HELIX_NEGATIVE_X_AXIS','A point on the negative X axis is assigned the wrong azimuth',
            [hf+'#L912-L921'],
            'Exact finite negative-X/y=0 boundary in the native helix input conversion. Frequency in real input is not measured here.',{
            double[][] exact=new double[9][3]
            for(int i=0;i<exact.length;i++) {
                double a=Math.PI+0.04d*i
                exact[i]=[30d+90d*Math.cos(a),90d*Math.sin(a),15d+90d*0.04d*i/Math.tan(Math.toRadians(57d))] as double[]
            }
            exact[0][1]=0d
            double[][] near=exact.collect{it.clone()} as double[][];near[0][1]=1e-10d
            def wrong=new HelixFitJava().HelixFitWeighted(exact.length,exact,null,0)
            def right=new HelixFitJava().HelixFitWeighted(near.length,near,null,0)
            [reproduced:Math.abs(Math.abs(right.get_Rho())-90d)<0.1d && Math.abs(Math.abs(wrong.get_Rho())-90d)>1d,
             expected:[known_circle_radius_mm:90d,continuity_under_y_perturbation_mm:1e-10d],
             observed:[exact_axis_fit:helix(wrong),near_axis_control_fit:helix(right)],
             reason:'atan(y/x) and strict y>0/y<0 quadrant corrections omit the x<0,y=0 case.']
        }))

        results.add(check('AHDC_HIT_SORT_TRANSITIVITY','Hit natural ordering violates transitivity at the wire seam',
            [hc+'#L78-L100','https://docs.oracle.com/en/java/javase/21/docs/api/java.base/java/lang/Comparable.html'],
            'Native ordering API. Inspected current AI_GNN preclustering uses explicit comparators; this is not evidence of a current sorting failure in its path.',{
            def wires=[1,2,47].collect{w->detectorHit(ideal,w,1,1,w)}
            int ab=wires[0].compareTo(wires[1]),bc=wires[1].compareTo(wires[2]),ac=wires[0].compareTo(wires[2])
            [reproduced:ab<0 && bc<0 && ac>0,expected:'If 1<2 and 2<47, ordering must also give 1<47.',
             observed:[compare_1_2:ab,compare_2_47:bc,compare_1_47:ac],
             controls:[native_detector_wire_count:wires[0].getNbOfWires(),self_comparison:wires[0].compareTo(wires[0])],
             reason:'Special-casing the circular wrap inside a linear Comparable creates a cycle.']
        }))

        results.add(check('AHDC_LR_ANGLE_WRAP','Left/right residual changes sign under a rigid rotation',
            [alertSource('org/jlab/rec/ahdc/KalmanFilter/KFitter.java')+'#L125-L135'],
            'Signed LR residual only. The ordinary D=doca-residual study does not use residual_LR.',{
            Hit base=detectorHit(ideal,1,1,1,1,0.75d)
            def mid=base.getLine().midpoint()
            double radius=Math.hypot(mid.x(),mid.y())
            double bx=mid.x()-2d*mid.y()/radius,by=mid.y()+2d*mid.x()/radius,bz=mid.z()
            Line3D link=base.getLine().distance(new org.jlab.geom.prim.Point3D(bx,by,bz))
            def c=link.lerpPoint(base.getDoca()/link.length())
            double center=(Math.atan2(by,bx)+Math.atan2(c.y(),c.x()))/2d
            double seamRotation=180d-Math.toDegrees(center)
            List<Map> samples=[]
            for(double rot:[0d,20d,seamRotation]) {
                double a=Math.toRadians(rot)
                Hit h=detectorHit(geometry(rot),1,1,1,1,0.75d)
                double[] s=[bx*Math.cos(a)-by*Math.sin(a),bx*Math.sin(a)+by*Math.cos(a),bz,350d,0d,160d] as double[]
                KFitter fitter=new KFitter(new ArrayRealVector(s),MatrixUtils.createRealIdentityMatrix(6),null,null)
                samples.add([rotation_deg:rot,ordinary_residual_mm:fitter.residual(h),lr_residual_mm:fitter.residual_LR(h)])
            }
            boolean stableOrdinary=samples.every{Math.abs(it.ordinary_residual_mm-samples[0].ordinary_residual_mm)<1e-8}
            [reproduced:stableOrdinary && samples[0].lr_residual_mm*samples[2].lr_residual_mm<0d,
             expected:'A rigid common rotation leaves both the distance and the physical left/right side unchanged.',
             observed:[native_samples:samples],controls:[ordinary_residual_invariant:stableOrdinary],
             reason:'Native code takes the sign of a raw atan2-angle difference without wrapping the difference.']
        }))

        results.add(check('AHDC_KALMAN_BATCH_EXCEPTION','One candidate exception leaves later candidates unprocessed without a failure result',
            [alertSource('org/jlab/rec/ahdc/KalmanFilter/KalmanFilter.java')+'#L52-L235',
             alertSource('org/jlab/service/alert/ALERTEngine.java')+'#L748-L762'],
            'Explicit fault-injection test of failure handling. The bad candidate intentionally lacks wire geometry; it is not evidence that this malformed case occurred in detector data.',{
            Track control=straightCandidate(false)
            new KalmanFilter(PDGDatabase.getParticleById(2212),1).propagation(new ArrayList<Track>([control]),0d,false)
            Track first=straightCandidate(true),later=straightCandidate(false)
            Map initial=state(later)
            Logger logger=Logger.getLogger(KalmanFilter.name);Level prior=logger.getLevel()
            List<String> caught=[]
            Handler listener=new Handler(){
                void publish(LogRecord r){if(r.thrown!=null)caught.add(r.thrown.class.name)}
                void flush(){};void close(){}
            }
            listener.setLevel(Level.ALL);logger.setLevel(Level.ALL);logger.addHandler(listener)
            boolean returnedNormally=false
            try {
                new KalmanFilter(PDGDatabase.getParticleById(2212),1).propagation(new ArrayList<Track>([first,later]),0d,false)
                returnedNormally=true
            } finally {logger.removeHandler(listener);logger.setLevel(prior);listener.close()}
            Map after=state(later)
            [reproduced:control.get_path()>1d && returnedNormally && !caught.isEmpty() && after==initial,
             expected:'Process remaining candidates or explicitly reject/mark the failed event; do not return a partially processed list as normal output.',
             observed:[single_good_control:state(control),later_before:initial,later_after:after,
                       returned_normally:returnedNormally,logged_exception_types:caught],
             controls:[same_later_candidate_alone_has_positive_path:control.get_path()>1d],
             reason:'The catch surrounds the whole candidate loop and suppresses the exception; the engine subsequently writes the track list.']
        }))

        results.add(check('AHDC_HALF_PI_CONSTANT','The native half-pi literal differs from pi/2',
            [hf+'#L270',hf+'#L418-L446'],
            'Minor constant error in helix angular algebra. A measured detector impact or complete phi bias is not attributed to this constant alone.',{
            double literal=1.57074635d
            def constants=readClassDoubles(HelixFitJava)
            [reproduced:constants.contains(literal) && Math.abs(literal-Math.PI/2d)>4e-5d,
             expected:[half_pi_rad:Math.PI/2d],
             observed:[native_literal_rad:literal,error_rad:literal-Math.PI/2d,error_deg:Math.toDegrees(literal-Math.PI/2d)],
             controls:[literal_read_from_loaded_native_class:constants.contains(literal)],
             reason:'The value used as a right angle is not the mathematical pi/2 value.']
        }))

        results.add(check('AHDC_GNN_SAME_STEREO_PAIRING','GNN pairs equal-stereo layers as though they supplied stereo Z',
            [gp+'#L88-L124',gf+'#L105-L155',cc+'#L59-L67',dr+'#L388-L394'],
            'Native AI_GNN conversion after graph component selection, then native DOCA refinement and seed fitting. No network inference or real-event frequency measurement is performed by this fixture.',{
            Hit a=detectorHit(ideal,1,3,1,1),b=detectorHit(ideal,2,3,2,1)
            Map control=componentOutcome(ideal,0.75d),counterexample=componentOutcome(ideal,2.8d)
            double difference=stereo(a.getLine())-stereo(b.getLine())
            [reproduced:Math.abs(difference)<1e-12d && control.finite_input && counterexample.finite_input &&
                control.clusters>=3 && counterexample.clusters>=3 && control.all_refined_points_finite &&
                Double.isFinite(control.fit.z as double) && !counterexample.all_refined_points_finite &&
                !Double.isFinite(counterexample.fit.z as double),
             expected:'An equal-twist layer pair cannot supply Z through division by the twist difference; use an applicable finite construction or explicit invalid-result handling.',
             observed:[sl3_layer1_twist_rad:stereo(a.getLine()),sl3_layer2_twist_rad:stereo(b.getLine()),
                       twist_difference_rad:difference,control:control,counterexample:counterexample],
             controls:[finite_inputs_only:true,official_geometry_factory:true,network_selection_not_simulated:true],
             reason:'The GNN helper pairs both layers within one superlayer. Their native ideal stereo twists are equal. AHDCCluster divides by the zero/tiny difference; DOCA fallback can preserve this Z into the seed fit.']
        }))

        results.add(check('AHDC_GNN_PRECLUSTER_SIZE','Largest-precluster selection compares layer size rather than candidate size',
            [gp+'#L98-L108',pc+'#L27-L32'],
            'AI_GNN component with two disjoint preclusters in one layer. The fixture supplies a six-hit component and produces three clusters; actual component frequency is not measured.',{
            List<Hit> input=[];int id=0
            for(int wire:[1,18,19,20]) input.add(detectorHit(ideal,++id,2,1,wire))
            PreClusterFinder group=new PreClusterFinder();group.findPreclusters(new ArrayList<Hit>(input))
            def before=group.get_AHDCPreClusters().collect{p->[hits:p.get_hits_list().size(),
                wires:p.get_hits_list().collect{it.getWireId()},compared_value:p.get_Num_wire()]}
            input.add(detectorHit(ideal,++id,1,1,1));input.add(detectorHit(ideal,++id,5,1,1))
            def made=buildGnnComponent(input)
            def selected=made.collectMany{it.get_PreClusters_list()}.find{it.get_Super_layer()==2}
            def alone=buildGnnComponent([18,19,20].collect{wire->detectorHit(ideal,wire,2,1,wire)})
            int aloneSize=alone[0].get_PreClusters_list()[0].get_hits_list().size()
            [reproduced:before.collect{it.hits}.sort()==[1,3] && before.every{it.compared_value==56d} &&
                selected.get_hits_list().size()==1 && aloneSize==3 && made.size()==3,
             expected:'The documented largest-group selection retains three hits instead of one.',
             observed:[available_preclusters:before,selected_wires:selected.get_hits_list().collect{it.getWireId()},
                       selected_hits:selected.get_hits_list().size(),produced_clusters:made.size(),large_group_alone_hits:aloneSize],
             controls:[the_three_hit_precluster_is_valid_alone:aloneSize==3],
             reason:'PreCluster.get_Num_wire stores the layer\'s total wire count; it is 56 for both candidates and cannot select the one with more hits.']
        }))

        results.add(check('AHDC_CLUSTER_PHI_WRAP','Cluster Z depends on crossing the azimuth wrap seam',
            [cc+'#L63-L67',pc+'#L41',gf+'#L209-L240'],
            'Native two-precluster stereo constructor. This control uses an opposite-stereo SL1/SL2 pair; AI_GNN also calls this constructor, but currently pairs same-superlayer layers as separately documented.',{
            List<Map> rotations=[]
            for(double angle:[0d,40d,270d]) {
                def d=geometry(angle)
                Hit ha=detectorHit(d,1,1,1,1),hb=detectorHit(d,2,2,1,1)
                def a=singleton(ha),b=singleton(hb),c=new AHDCCluster(a,b)
                rotations.add([rotation_deg:angle,x:c.get_X(),y:c.get_Y(),z_mm:c.get_Z(),
                    phi_a:a.get_Phi(),phi_b:b.get_Phi(),twist_a:stereo(ha.getLine()),twist_b:stereo(hb.getLine())])
            }
            double jump=rotations[2].z_mm-rotations[0].z_mm
            double wrapEffect=2d*Math.PI*350.5d/Math.abs(rotations[0].twist_a-rotations[0].twist_b)
            [reproduced:Math.abs(rotations[1].z_mm-rotations[0].z_mm)<1e-8d &&
                Math.abs(jump)>1000d && Math.abs(Math.abs(jump)-wrapEffect)<1e-6d,
             expected:'Rotating both endplates and both wires around z changes x/y but leaves the inferred z unchanged.',
             observed:[native_rotations:rotations,z_jump_mm:jump,predicted_single_wrap_jump_mm:wrapEffect],
             controls:[no_seam_control_z_difference_mm:rotations[1].z_mm-rotations[0].z_mm],
             reason:'Two independently wrapped precluster azimuths are subtracted without wrapping their difference.']
        }))

        results.add(check('AHDC_PRECLUSTER_COMPARE_ANTISYMMETRY','Precluster ordering contradicts itself when reversed',
            [pc+'#L47-L52','https://docs.oracle.com/en/java/javase/21/docs/api/java.base/java/lang/Comparable.html'],
            'Public ordering API. No inspected current AI_GNN path uses PreCluster natural ordering; no current recook impact is claimed.',{
            def inner=singleton(detectorHit(ideal,1,1,1,1))
            def outer=singleton(detectorHit(ideal,2,2,1,1))
            int a=inner.compareTo(outer),b=outer.compareTo(inner)
            List<PreCluster> ordered=new ArrayList<PreCluster>([outer,inner]);Collections.sort(ordered)
            [reproduced:a==0 && b==1 && inner.compareTo(inner)==0,
             expected:'sign(compare(a,b)) must equal -sign(compare(b,a)).',
             observed:[compare_inner_outer:a,compare_outer_inner:b,native_sort_radii_mm:ordered.collect{it.get_Radius()}],
             controls:[self_compare:inner.compareTo(inner)],
             reason:'The implementation returns 1 for larger items and 0 for every other item; it never returns a negative value.']
        }))

        results.add(check('AHDC_STRAGGLING_ENERGY_UNITS','Energy-straggling variance contains an extra factor of 1000',
            [alertSource('org/jlab/rec/ahdc/KalmanFilter/KFitter.java')+'#L51-L84',
             OFFICIAL+'common-tools/clas-tracking/src/main/java/org/jlab/clas/tracking/kalmanfilter/Material.java'],
            'Native KF prediction energy-variance term. The test isolates unit consistency; it does not validate the complete physical straggling model or quantify the effect on detector fits.',{
            def proton=PDGDatabase.getParticleById(2212)
            double[] initial=[10d,0d,4d,450d,80d,170d] as double[]
            def propagator=new Propagator(new RungeKutta4(proton,6,[0d,0d,0d] as double[]))
            def fit=new KFitter(new ArrayRealVector(initial),MatrixUtils.createRealMatrix(6,6),
                propagator,MaterialMap.generateMaterials())
            fit.predict(new RadialSurfaceKFHit(20d),true)
            def step=fit.getStepper(),covariance=fit.getErrorCovarianceMatrix()
            double mass=proton.mass()*1000d
            double electron=org.jlab.clas.pdg.PhysicsConstants.massElectron()*1000d
            double p=step.p(),energy=Math.sqrt(p*p+mass*mass),tau=(energy-mass)/mass
            double betaSquared=tau*(tau+2d)/Math.pow(tau+1d,2)
            double tmax=2d*electron*tau*(tau+2d)/(1d+2d*(tau+1d)*electron/mass+Math.pow(electron/mass,2))
            double consistent=step.material.getDensity()*0.307075d*step.material.getZoverA()/betaSquared*
                tmax*(step.s/10d)*(1d-betaSquared/2d)
            double loss=Math.abs(step.dEdx)
            double momentumDerivative=(energy+loss)/Math.sqrt(Math.pow(energy+loss,2)-mass*mass)
            double momentumVarianceTrace=covariance.getEntry(3,3)+covariance.getEntry(4,4)+covariance.getEntry(5,5)
            double recovered=momentumVarianceTrace/(momentumDerivative*momentumDerivative)
            double ratio=recovered/consistent
            boolean allFinite=finite([p,step.s,step.dEdx,tmax,consistent,recovered,ratio] as Object[])
            [reproduced:allFinite && step.s>0d && consistent>0d && Math.abs(ratio-1000d)<1e-6d,
             expected:[same_native_formula_with_consistent_MeV_units_sigma2_MeV2:consistent,
                       coefficient_MeV_cm2_per_g:0.307075d],
             observed:[native_recovered_sigma2_MeV2:recovered,ratio:ratio,
                       momentum_variance_trace_MeV2:momentumVarianceTrace,step_path_mm:step.s,
                       final_momentum_MeV:p,energy_loss_MeV:loss,tmax_MeV:tmax],
             controls:[initial_covariance_zero:true,all_values_finite:allFinite,
                       native_stepper_and_native_material_used:true],
             reason:'Native tmax is already in MeV, while K=0.000307075 is in GeV units. Multiplying their mixed-unit product by 1000 squared gives one extra factor of 1000.']
        }))

        return results
    }
}
