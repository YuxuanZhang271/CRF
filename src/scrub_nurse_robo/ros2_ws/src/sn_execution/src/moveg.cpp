#include "sn_execution/moveg.h"

// Include standard libraries:
#include <string>
#include <vector>

// Include RCLCPP and RCLCPP_ACTION:
#include "rclcpp/rclcpp.hpp"
#include "rclcpp_action/rclcpp_action.hpp"

// Include MoveIt!2:
#include <moveit/move_group_interface/move_group_interface_improved.h>
#include <moveit/planning_scene_interface/planning_scene_interface.h>

// Include the move ROS2 ACTION:
#include "sn_data/action/move.hpp"

// ROS 2 MSG -> SPECIFICATIONS:
#include "sn_data/msg/specs.hpp"

// MoveG:
MoveGSTRUCT MoveGAction (double VAL, std::vector<double> JP, sn_data::msg::Specs SPECIFICATIONS){

    MoveGSTRUCT RESULT;
    double GPMax, GPMin;
    std::vector<double> JointsVector;

    GPMax = SPECIFICATIONS.ee_max;
    GPMin = SPECIFICATIONS.ee_min;
    JointsVector = SPECIFICATIONS.ee_vector;

    // 1. CALCULATIONS -> Check VALUE is between 0 and 100:
    if (VAL < 0 || VAL > 100){
        
        RESULT.RES = "Gripper INPUT VALUE is not correct! It should be [0, 100]. Try again.";
        RESULT.JP = JP;

        return(RESULT); // RETURN ERROR message.
    };

    // 2. CONVERT -> VAL to GripperPose value (GP):
    double GP = (GPMax - GPMin) * (VAL/100.0);

    // 3. SET GRIPPER POSE vector:
    for (int i=0; i<JP.size(); i++){
        JP[i] = GP*JointsVector[i];
    };

    RESULT.RES = "LIMITS: OK";
    RESULT.JP = JP;

    // 4. RETURN -> RESULT:
    return(RESULT);

};